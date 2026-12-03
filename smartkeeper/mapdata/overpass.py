"""Overpass API 的地址和查询。"""

from __future__ import annotations

# 公共镜像，按顺序试（出错快的在前，出错时常常卡住不回的放后面）
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)


# 有名字的这些设施单独取来当地标（玩家会找的地方）；商店、餐馆太多，不取
PLACES = "|".join(
    (
        "hospital",
        "clinic",
        "doctors",
        "pharmacy",
        "police",
        "fire_station",
        "place_of_worship",
        "school",
        "university",
        "college",
        "library",
        "townhall",
        "courthouse",
        "embassy",
        "post_office",
        "community_centre",
        "theatre",
        "cinema",
        "arts_centre",
        "bank",
    )
)


def overpass_query(s: float, w: float, n: float, e: float) -> str:
    bb = f"({s},{w},{n},{e})"
    return f"""[out:json][timeout:300];
(
  way["building"]{bb};
  relation["building"]["type"="multipolygon"]{bb};
  way["building:part"]{bb};
  relation["building:part"]["type"="multipolygon"]{bb};
  way["highway"]{bb};
  way["leisure"~"^(park|garden)$"]{bb};
  way["landuse"~"^(grass|recreation_ground|reservoir)$"]{bb};
  way["natural"="water"]{bb};
  way["waterway"="riverbank"]{bb};
  node["name"]["tourism"]{bb};
  node["name"]["historic"]{bb};
  node["name"]["railway"="station"]{bb};
  node["name"]["amenity"~"^({PLACES})$"]{bb};
  way["name"]["amenity"~"^({PLACES})$"]{bb};
  node["name"]["healthcare"]{bb};
);
out geom;"""
