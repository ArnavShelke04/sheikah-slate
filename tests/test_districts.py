import logging

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Base, District
from app.risk.districts import load_districts, store_districts


def test_loads_demo_state_districts_with_lgd_codes():
    index = load_districts()

    assert len(index.districts) == 25
    dehradun = index.match("49", "Dehradun", "Uttarakhand")
    assert dehradun is not None
    assert dehradun.name == "Dehradun"
    assert dehradun.state == "Uttarakhand"
    assert index.match("", "Chamba", "Himachal Pradesh").lgd_code == "16"


def test_matches_district_aliases():
    index = load_districts()

    assert index.match(None, "Rudraprayag", "Uttarakhand").lgd_code == "54"
    assert index.match(None, "Rudra Prayag", "Uttarakhand").lgd_code == "54"
    assert index.match(None, "Uttarkashi", "Uttarakhand").lgd_code == "57"
    assert index.match(None, "Lahaul and Spiti", "Himachal Pradesh").lgd_code == "21"
    assert index.match(None, "Lahaul & Spiti", "Himachal Pradesh").lgd_code == "21"
    assert index.match(None, "Simla", "Himachal Pradesh").lgd_code == "23"
    assert index.unmatched_total == 0


def test_unmatched_district_is_logged_and_counted(caplog):
    index = load_districts()

    with caplog.at_level(logging.WARNING, logger="app.risk.districts"):
        found = index.match("999", "Atlantis", "Nowhere")

    assert found is None
    assert index.unmatched_total == 1
    assert index.unmatched_counts["Atlantis"] == 1
    assert "Unmatched alert district" in caplog.text
    assert "Atlantis" in caplog.text


def test_point_in_polygon_lookup():
    index = load_districts()

    district = index.district_at(30.3165, 78.0322)  # Dehradun
    assert district is not None
    assert district.lgd_code == "49"

    assert index.district_at(0.0, 0.0) is None


def test_store_districts_writes_rows():
    index = load_districts()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        store_districts(session, index)
        rows = session.query(District).all()
        assert len(rows) == 25
        by_code = {row.lgd_code: row for row in rows}
        assert '"Rudraprayag"' in (by_code["54"].aliases or "")
        assert "Feature" not in by_code["54"].geometry
