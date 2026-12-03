"""经纬度与以地图原点为基准的平面米制坐标（x 向东，y 向北）互相转换。用等距方位投影。"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry.base import BaseGeometry


@lru_cache(maxsize=32)
def _transformers(lon0: float, lat0: float) -> tuple[Transformer, Transformer]:
    proj = f"+proj=aeqd +lat_0={lat0} +lon_0={lon0} +x_0=0 +y_0=0 +ellps=WGS84 +units=m +no_defs"
    fwd = Transformer.from_crs("EPSG:4326", proj, always_xy=True)
    inv = Transformer.from_crs(proj, "EPSG:4326", always_xy=True)
    return fwd, inv


def to_meters(lon0: float, lat0: float, lon: float, lat: float) -> tuple[float, float]:
    x, y = _transformers(lon0, lat0)[0].transform(lon, lat)
    return float(x), float(y)


def to_lonlat(lon0: float, lat0: float, x: float, y: float) -> tuple[float, float]:
    lon, lat = _transformers(lon0, lat0)[1].transform(x, y)
    return float(lon), float(lat)


def geom_to_meters[G: BaseGeometry](lon0: float, lat0: float, geom: G) -> G:
    """整个几何形状（经纬度）换成以 (lon0, lat0) 为原点的米。"""
    fwd = _transformers(lon0, lat0)[0]
    return shapely.transform(geom, lambda c: np.column_stack(fwd.transform(c[:, 0], c[:, 1])))


def geom_to_lonlat[G: BaseGeometry](lon0: float, lat0: float, geom: G) -> G:
    """整个几何形状（以 (lon0, lat0) 为原点的米）换成经纬度。"""
    inv = _transformers(lon0, lat0)[1]
    return shapely.transform(geom, lambda c: np.column_stack(inv.transform(c[:, 0], c[:, 1])))
