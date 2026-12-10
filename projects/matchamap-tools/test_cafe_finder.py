"""Pure-logic tests for cafe_finder.py. Network calls are stubbed."""

import io
import json

import pytest

import urllib.request

import cafe_finder
from cafe_finder import Cafe

OSM_NODE_ID = 42
LAT = 43.65
LON = -79.38
RADIUS = 500
FULL_SIGNAL_TAGS = {"website": "https://x.test", "phone": "1", "opening_hours": "24/7"}


def _cafe(name: str, tags: dict[str, str]) -> Cafe:
    cafe = Cafe(osm_id="node/1", name=name, lat=LAT, lon=LON, tags=tags)
    cafe.compute_scores()
    return cafe


def test_matcha_score_counts_keywords_in_name_and_tags() -> None:
    plain = _cafe("Joe's Diner", {})
    matcha = _cafe("Matcha House", {"description": "ceremonial matcha"})
    assert plain.matcha_score == 0
    assert matcha.matcha_score > plain.matcha_score


def test_quality_score_sums_present_signals() -> None:
    assert _cafe("A", {}).quality_score == 0
    expected = sum(cafe_finder.QUALITY_SIGNALS[t] for t in FULL_SIGNAL_TAGS)
    assert _cafe("A", FULL_SIGNAL_TAGS).quality_score == expected


def test_address_joins_parts_or_reports_unknown() -> None:
    tags = {"addr:housenumber": "1", "addr:street": "Main St", "addr:city": "Toronto"}
    assert _cafe("A", tags).address == "1, Main St, Toronto"
    assert _cafe("A", {}).address == "Address unknown"


def test_contact_properties_fall_back_to_contact_tags() -> None:
    cafe = _cafe("A", {"contact:website": "w", "contact:phone": "p"})
    assert (cafe.website, cafe.phone, cafe.hours) == ("w", "p", "")


def test_geojson_feature_shape() -> None:
    feature = _cafe("A", {"addr:street": "Main", "wifi": "yes"}).to_geojson_feature()
    assert feature["geometry"]["coordinates"] == [LON, LAT]
    assert feature["properties"]["wifi"] == "yes"
    assert "addr:street" not in feature["properties"]


def test_build_overpass_query_embeds_radius_and_point() -> None:
    query = cafe_finder.build_overpass_query(LAT, LON, RADIUS)
    assert f"around:{RADIUS},{LAT},{LON}" in query
    assert query.startswith("[out:json]")


class _FakeResponse(io.BytesIO):
    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _stub_urlopen(monkeypatch: pytest.MonkeyPatch, payload: object) -> None:
    body = json.dumps(payload).encode()

    def fake_urlopen(*_args: object, **_kwargs: object) -> _FakeResponse:
        return _FakeResponse(body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)


def test_fetch_cafes_dedupes_skips_other_types_and_sorts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = {"type": "node", "id": OSM_NODE_ID, "lat": LAT, "lon": LON,
            "tags": {"name": "Plain Cafe"}}
    matcha = {"type": "node", "id": 7, "lat": LAT, "lon": LON,
              "tags": {"name": "Matcha Place"}}
    way = {"type": "way", "id": 9, "tags": {"name": "Way Cafe"}}
    other = {"type": "relation", "id": 1}
    _stub_urlopen(monkeypatch, {"elements": [node, node, matcha, way, other]})
    cafes = cafe_finder.fetch_cafes(LAT, LON, RADIUS)
    assert [c.osm_id for c in cafes][0] == "node/7"
    assert sorted(c.osm_id for c in cafes) == ["node/42", "node/7", "way/9"]
    way_cafe = next(c for c in cafes if c.osm_id == "way/9")
    assert (way_cafe.lat, way_cafe.lon) == (LAT, LON)


def test_geocode_city_parses_first_result(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_urlopen(monkeypatch, [{"lat": "43.65", "lon": "-79.38"}])
    assert cafe_finder.geocode_city("Toronto") == (LAT, LON)


def test_geocode_city_rejects_empty_result(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_urlopen(monkeypatch, [])
    with pytest.raises(ValueError):
        cafe_finder.geocode_city("Nowhere")
