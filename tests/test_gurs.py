"""Tests for GURS CQL builder, coordinate rounding, centroid, and batch caching."""

from __future__ import annotations

import pytest

from kmetijska.gurs import (
    build_cql_filter,
    fetch_parcel_batch,
    geometry_bbox,
    geometry_centroid_lat_lon,
    round_coords,
)


def test_build_cql_filter_validates_and_sanitizes() -> None:
    cql = build_cql_filter("1728", ["1", "123/4", "bad; DROP TABLE x"])
    assert cql == "KO_ID = 1728 AND ST_PARCELE IN ('1', '123/4')"

    with pytest.raises(ValueError):
        build_cql_filter("abc", ["1"])


def test_round_coords_and_centroid() -> None:
    coords = [[[14.5090630612, 46.0501751234], [14.5100630612, 46.0521751234]]]
    rounded = round_coords(coords, 6)
    assert rounded == [[[14.509063, 46.050175], [14.510063, 46.052175]]]
    geom = {"type": "Polygon", "coordinates": rounded}
    assert geometry_bbox(geom) == [14.509063, 46.050175, 14.510063, 46.052175]
    assert geometry_centroid_lat_lon(geom) == [46.051175, 14.509563]


def test_fetch_parcel_batch_caches_found_and_missing() -> None:
    class _FakeResp:
        status_code = 200
        headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "features": [
                    {
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[14.5, 46.0], [14.6, 46.0], [14.6, 46.1], [14.5, 46.0]]
                            ],
                        },
                        "properties": {
                            "EID_PARCELA": "100100000278020265",
                            "NAZIV": "1728 LJUBLJANA MESTO",
                            "ST_PARCELE": "1",
                            "POVRSINA": 125.4,
                        },
                    }
                ]
            }

    class _FakeClient:
        def get(self, url, params=None):
            assert "KO_ID = 1728" in params["filter"]
            return _FakeResp()

    results = fetch_parcel_batch(_FakeClient(), "1728", ["1", "999/9"])
    assert results["1728/1"].found is True
    assert results["1728/1"].area_m2 == 125
    assert results["1728/1"].ko_name == "LJUBLJANA MESTO"
    assert results["1728/1"].centroid == [46.05, 14.55]
    assert results["1728/999/9"].found is False
    assert results["1728/999/9"].geometry is None
