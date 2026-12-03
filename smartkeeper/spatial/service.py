"""Spatial 接口的实现，薄薄包一层 geometry 里的纯函数。"""

from __future__ import annotations

from collections.abc import Sequence

from smartkeeper.contracts import (
    Body,
    BuildingDamage,
    LosResult,
    MapChange,
    MapData,
    MapRow,
    Point,
    QueryResult,
    SweepShape,
    Track,
    ViewSlab,
)
from smartkeeper.spatial import damage, flight, kinetic, roofwalk
from smartkeeper.spatial import geometry as g
from smartkeeper.spatial import route as ground


class ShapelySpatial:
    def within(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        bodies: Sequence[Body],
        center: Point,
        radius: float,
    ) -> QueryResult:
        return g.within(m, changes, bodies, center, radius)

    def sweep(
        self, m: MapData, changes: Sequence[MapChange], bodies: Sequence[Body], shape: SweepShape
    ) -> QueryResult:
        return g.sweep(m, changes, bodies, shape)

    def damage(
        self, m: MapData, changes: Sequence[MapChange], shape: SweepShape
    ) -> tuple[BuildingDamage, ...]:
        return damage.damage(m, changes, shape)

    def line_of_sight(
        self, m: MapData, changes: Sequence[MapChange], a: Point, b: Point
    ) -> LosResult:
        return g.line_of_sight(m, changes, a, b)

    def perceivable(
        self, m: MapData, changes: Sequence[MapChange], observer: Body, bodies: Sequence[Body]
    ) -> list[str]:
        return g.perceivable(m, changes, observer, bodies)

    def distance(self, a: Point, b: Point) -> float:
        return g.dist3(a, b)

    def locate(self, m: MapData, name: str | None = None, point: Point | None = None) -> list[str]:
        return g.locate(m, name, point)

    def survey(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        center: Point | None,
        radius: float | None,
        origin: Point | None,
    ) -> list[MapRow]:
        return g.survey(m, changes, center, radius, origin)

    def in_bounds(self, m: MapData, p: Point) -> bool:
        return g.in_bounds(m, p)

    def inside_feature(self, m: MapData, feature_id: str, p: Point) -> bool:
        return g.inside_feature(m, feature_id, p)

    def feature_within(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        feature_id: str,
        center: Point,
        radius: float,
    ) -> bool:
        return g.feature_within(m, changes, feature_id, center, radius)

    def route(
        self, m: MapData, a: Point, b: Point, roads: bool = True
    ) -> list[tuple[float, float]]:
        return ground.route(m, a, b, roads)

    def flight_path(
        self, m: MapData, changes: Sequence[MapChange], a: Point, b: Point, ceiling: float
    ) -> list[Point] | None:
        return flight.flight_path(m, changes, a, b, ceiling)

    def roof_under(self, m: MapData, changes: Sequence[MapChange], p: Point) -> str | None:
        return g.roof_under(m, changes, p)

    def outside_point(self, m: MapData, feature_id: str, p: Point) -> tuple[float, float]:
        return g.outside_point(m, feature_id, p)

    def building_at(self, m: MapData, changes: Sequence[MapChange], p: Point) -> str | None:
        return g.building_at(m, changes, p)

    def surface_below(
        self, m: MapData, changes: Sequence[MapChange], x: float, y: float
    ) -> tuple[float, str | None]:
        return g.surface_below(m, changes, x, y)

    def footing(
        self, m: MapData, changes: Sequence[MapChange], p: Point
    ) -> tuple[str, float] | None:
        return g.footing(m, changes, p)

    def roof_path(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        feature_id: str,
        a: Point,
        b: Point,
        max_slope: float,
        max_step: float,
    ) -> list[Point] | None:
        return roofwalk.roof_path(m, changes, feature_id, a, b, max_slope, max_step)

    def building_spot(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        feature_id: str,
        z: float | None,
        roof: bool = False,
    ) -> Point:
        return g.building_spot(m, changes, feature_id, z, roof)

    def flight_blockers(
        self, m: MapData, changes: Sequence[MapChange], pts: Sequence[Point]
    ) -> list[str]:
        return g.flight_blockers(m, changes, pts)

    def viewshed(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        observer: Point,
        inside: str | None,
        radius: float,
    ) -> tuple[ViewSlab, ...]:
        return g.viewshed(m, changes, observer, inside, radius)

    def seen_spans(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        observer: Track,
        target: Track,
        radius: float,
    ) -> list[tuple[float, float]]:
        return kinetic.seen_spans(m, changes, observer, target, radius)

    def near_spans(self, a: Track, b: Track, radius: float) -> list[tuple[float, float]]:
        return kinetic.near_spans(a, b, radius)

    def enters(
        self, m: MapData, track: Track, center: Point, radius: float, feature_id: str | None = None
    ) -> float | None:
        return kinetic.enters(m, track, center, radius, feature_id)

    def along(self, m: MapData, points: Sequence[Point], radius: float) -> list[str]:
        return kinetic.along(m, points, radius)
