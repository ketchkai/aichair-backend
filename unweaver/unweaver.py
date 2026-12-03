"""
unweaver: builds a routable network from OSM nodes and ways, saves it as a GeoPackage, and finds
shortest paths on it

    nodes, ways = get_data()
    build(nodes, ways, "unweaver.gpkg")
    shortest_path("unweaver.gpkg", (lon1, lat1), (lon2, lat2))

get_data()       the OSM nodes and ways, read from stub_data.osm for now
build()          the precomputing: rounds node coordinates to `precision` decimals (everything that
                 rounds to the same point is one node), saves the nodes with an R-tree spatial index,
                 and saves the edges with weights from weight()
weight()         the weight of going from one node position to the next. a stub: the distance in meters
shortest_path()  snaps start and end onto the nearest nodes through the R-tree, then runs Dijkstra

the GeoPackage opens in GDAL/QGIS and loads into PostGIS with
    ogr2ogr -f PostgreSQL PG:"host=... dbname=... user=..." unweaver.gpkg -preserve_fid
"""

from __future__ import annotations

from contextlib import closing
import heapq
import math
import os
import sqlite3
import struct
import xml.etree.ElementTree as ET

EARTH_RADIUS_M = 6_371_008.8
STUB_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stub_data.osm")


def get_data(path: str = STUB_DATA):
    """-> (nodes, ways) from an OSM XML file, the stub data by default.
    nodes: {osm node id: (lon, lat)}, ways: {osm way id: [osm node ids]}"""
    root = ET.parse(path).getroot()
    nodes = {int(n.get("id")): (float(n.get("lon")), float(n.get("lat"))) for n in root.findall("node")}
    ways = {int(w.get("id")): [int(nd.get("ref")) for nd in w.findall("nd")] for w in root.findall("way")}
    return nodes, ways


def weight(a: tuple[float, float], b: tuple[float, float]) -> float:
    """weight of the edge from position a to position b, both (lon, lat). a stub: distance in meters"""
    return distance_m(a, b)


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """great-circle (haversine) distance in meters between two (lon, lat) points"""
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


# ---- build


def build(nodes: dict, ways: dict, path: str = "unweaver.gpkg", precision: int = 7) -> str:
    """precompute the network from get_data()'s nodes and ways and save it to the GeoPackage at path"""
    # every OSM node that rounds to the same point is the same graph node
    fid_of = {}  # rounded (lon, lat) -> node fid
    edges = []  # (source fid, target fid, source position, target position)
    for refs in ways.values():
        points = [(round(nodes[r][0], precision), round(nodes[r][1], precision)) for r in refs if r in nodes]
        for point in points:
            fid_of.setdefault(point, len(fid_of) + 1)
        for a, b in zip(points, points[1:]):
            if a != b:
                edges.append((fid_of[a], fid_of[b], a, b))

    if os.path.exists(path):
        os.remove(path)
    with closing(sqlite3.connect(path)) as conn:
        _create_geopackage(conn)
        conn.executemany(
            "INSERT INTO nodes (fid, geom, lon, lat) VALUES (?, ?, ?, ?)",
            ((fid, _point_blob(p), *p) for p, fid in fid_of.items()),
        )
        # both directions, so a weight that depends on direction (like incline) works
        conn.executemany(
            "INSERT INTO edges (geom, source, target, cost, reverse_cost) VALUES (?, ?, ?, ?, ?)",
            ((_line_blob(a, b), s, t, weight(a, b), weight(b, a)) for s, t, a, b in edges),
        )
        # the R-tree spatial index over node positions, saved in the file
        conn.execute("INSERT INTO rtree_nodes_geom SELECT fid, lon, lon, lat, lat FROM nodes")
        lons, lats = [p[0] for p in fid_of], [p[1] for p in fid_of]
        conn.execute(
            "UPDATE gpkg_contents SET min_x = ?, min_y = ?, max_x = ?, max_y = ?",
            (min(lons), min(lats), max(lons), max(lats)),
        )
        conn.commit()
    return path


# ---- GeoPackage (http://www.geopackage.org/spec120/), written with plain sqlite3

GEOPACKAGE_SCHEMA = """
PRAGMA application_id = 1196444487;  -- "GPKG"
PRAGMA user_version = 10200;         -- spec 1.2
CREATE TABLE gpkg_spatial_ref_sys (
  srs_name TEXT NOT NULL, srs_id INTEGER PRIMARY KEY, organization TEXT NOT NULL,
  organization_coordsys_id INTEGER NOT NULL, definition TEXT NOT NULL, description TEXT);
INSERT INTO gpkg_spatial_ref_sys VALUES
  ('Undefined cartesian SRS', -1, 'NONE', -1, 'undefined', NULL),
  ('Undefined geographic SRS', 0, 'NONE', 0, 'undefined', NULL),
  ('WGS 84', 4326, 'EPSG', 4326, 'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433],AUTHORITY["EPSG","4326"]]', NULL);
CREATE TABLE gpkg_contents (
  table_name TEXT PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE, description TEXT DEFAULT '',
  last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER);
CREATE TABLE gpkg_geometry_columns (
  table_name TEXT NOT NULL, column_name TEXT NOT NULL, geometry_type_name TEXT NOT NULL,
  srs_id INTEGER NOT NULL, z TINYINT NOT NULL, m TINYINT NOT NULL, PRIMARY KEY (table_name, column_name));
CREATE TABLE gpkg_extensions (
  table_name TEXT, column_name TEXT, extension_name TEXT NOT NULL, definition TEXT NOT NULL, scope TEXT NOT NULL);

CREATE TABLE nodes (fid INTEGER PRIMARY KEY, geom POINT NOT NULL, lon REAL NOT NULL, lat REAL NOT NULL);
CREATE TABLE edges (
  fid INTEGER PRIMARY KEY, geom LINESTRING NOT NULL,
  source INTEGER NOT NULL REFERENCES nodes (fid), target INTEGER NOT NULL REFERENCES nodes (fid),
  cost REAL NOT NULL,          -- weight() from source to target
  reverse_cost REAL NOT NULL); -- weight() from target to source
CREATE VIRTUAL TABLE rtree_nodes_geom USING rtree(id, minx, maxx, miny, maxy);

INSERT INTO gpkg_contents (table_name, data_type, identifier, srs_id) VALUES
  ('nodes', 'features', 'nodes', 4326), ('edges', 'features', 'edges', 4326);
INSERT INTO gpkg_geometry_columns VALUES ('nodes', 'geom', 'POINT', 4326, 0, 0), ('edges', 'geom', 'LINESTRING', 4326, 0, 0);
INSERT INTO gpkg_extensions VALUES
  ('nodes', 'geom', 'gpkg_rtree_index', 'http://www.geopackage.org/spec120/#extension_rtree', 'write-only');
"""


def _create_geopackage(conn) -> None:
    conn.executescript(GEOPACKAGE_SCHEMA)


def _point_blob(p: tuple[float, float]) -> bytes:
    # GeoPackage header ("GP", version 0, little-endian with no envelope, srs 4326) + WKB point
    return b"GP\x00\x01" + struct.pack("<i", 4326) + struct.pack("<BIdd", 1, 1, *p)


def _line_blob(a: tuple[float, float], b: tuple[float, float]) -> bytes:
    # same header + WKB linestring with two points
    return b"GP\x00\x01" + struct.pack("<i", 4326) + struct.pack("<BII4d", 1, 2, 2, *a, *b)


# ---- shortest path


def shortest_path(path: str, start: tuple[float, float], end: tuple[float, float]) -> dict | None:
    """shortest path between two (lon, lat) points over the network build() saved at path.
    -> {"cost", "nodes": [fids], "coordinates": [[lon, lat], ...]}, or None if they aren't connected"""
    with closing(sqlite3.connect(path)) as conn:
        source, target = _snap(conn, *start), _snap(conn, *end)

        graph = {}  # node fid -> [(cost, next node fid)]
        for s, t, cost, reverse_cost in conn.execute("SELECT source, target, cost, reverse_cost FROM edges"):
            graph.setdefault(s, []).append((cost, t))
            graph.setdefault(t, []).append((reverse_cost, s))

        # Dijkstra
        best, came_from, queue = {source: 0.0}, {}, [(0.0, source)]
        while queue:
            cost, node = heapq.heappop(queue)
            if node == target:
                break
            if cost > best[node]:
                continue
            for step, nxt in graph.get(node, ()):
                if cost + step < best.get(nxt, math.inf):
                    best[nxt] = cost + step
                    came_from[nxt] = node
                    heapq.heappush(queue, (cost + step, nxt))
        if target not in best:
            return None

        fids = [target]
        while fids[-1] != source:
            fids.append(came_from[fids[-1]])
        fids.reverse()
        position = dict((fid, [lon, lat]) for fid, lon, lat in conn.execute("SELECT fid, lon, lat FROM nodes"))
        return {"cost": best[target], "nodes": fids, "coordinates": [position[f] for f in fids]}


def _snap(conn, lon: float, lat: float) -> int:
    """fid of the node nearest (lon, lat), found through the R-tree"""

    def nodes_within(dlon, dlat):
        return conn.execute(
            "SELECT n.fid, n.lon, n.lat FROM rtree_nodes_geom r JOIN nodes n ON n.fid = r.id"
            " WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ?",
            (lon - dlon, lon + dlon, lat - dlat, lat + dlat),
        ).fetchall()

    # grow a box around the point until it holds a node
    box = 0.0001
    while not (candidates := nodes_within(box, box)):
        if box > 360:
            raise ValueError("the network has no nodes")
        box *= 2
    # the nearest node in the box may not be the nearest overall, so look again out to its distance
    reach = min(distance_m((lon, lat), (x, y)) for _, x, y in candidates)
    dlat = math.degrees(reach / EARTH_RADIUS_M) * 1.01
    dlon = dlat / max(math.cos(math.radians(lat)), 1e-6)
    return min(nodes_within(dlon, dlat), key=lambda row: distance_m((lon, lat), row[1:]))[0]
