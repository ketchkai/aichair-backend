"""
NOTE : general overview + explanation for how to get unweaver working. 

unweaver_open: builds routes on stub_data.osm with the open-source Unweaver routing engine
(https://github.com/nbolten/unweaver)

    nodes, ways = get_data()
    G = build(nodes, ways, "project")
    shortest_path(G, (lon1, lat1), (lon2, lat2))

get_data()       the OSM nodes and ways, read from stub_data.osm
build()          writes the ways as GeoJSON lines into an Unweaver project folder, then has Unweaver
                 build its graph (graph.gpkg, with R-tree indexes) and work out every edge's weight
weight()         the weight of one edge, called by Unweaver for every edge during build(). a stub: its length
shortest_path()  Unweaver snaps start and end onto the nearest edges and runs Dijkstra

setup, once, from this folder:
    1. install Python 3.11. newer versions won't install the pinned Shapely and pyproj versions
    2. install SpatiaLite, the SQLite add-on Unweaver uses for map searches (Homebrew: libspatialite,
       Debian/Ubuntu: libsqlite3-mod-spatialite). if its mod_spatialite file isn't in /opt/homebrew/lib,
       set the SPATIALITE_PATH environment variable to it
    3. make a virtual environment and install the packages. Unweaver isn't on PyPI, so it comes from GitHub:
           python3.11 -m venv .venv
           (activate it: source .venv/bin/activate, or .venv\Scripts\activate on Windows)
           pip install -r requirements.txt
           pip install --no-deps https://github.com/nbolten/unweaver/archive/66352c181582d08a032a2af12dc14fd2415a7294.tar.gz

then, with the virtual environment active:
    python unweaver_open.py                                  builds the stub data and prints one route
    python -m unittest test_unweaver -v                      runs the tests

advice for future users:
- if you get "no attribute 'enable_load_extension'", your Python can't load SQLite add-ons (the Mac's
  built-in python3 is one of these). install Python another way, for example with Homebrew or pyenv
- weight() is where the real weight function goes. it's called once per edge during build(), and the
  result is saved, so after changing it, run build() again
- build() writes to the project folder it's given (graph.gpkg plus layers/paths.geojson), overwriting
  what's there
- the graph only has nodes where lines end or meet, so it has 15 nodes, not the stub's 20 OSM nodes
- a start or end point more than 30 m from every path gives "InvalidWaypoint"
- Unweaver has bugs this file works around: in shortest_path() and join_on_same_edge(), the cost of an edge
  cut at the start or end point, and a start and end on the same edge. G.edges(data=True) also crashes on
  Unweaver's graph, so use G.iter_edges()
"""

import collections
import collections.abc
import json
import os
import sqlite3
import xml.etree.ElementTree as ET

from shapely.geometry import mapping, shape
from shapely.ops import substring

#---- two fixes so Unweaver runs here, on a Mac with a current Python. they must come before Unweaver is imported

#1. Unweaver imports MutableMapping from its old place in collections, which Python 3.10 removed
collections.MutableMapping = collections.abc.MutableMapping

#2. Unweaver loads SpatiaLite as "mod_spatialite.so" (the Linux name) without turning on extension
#loading first. this makes every SQLite connection do both, using the file Homebrew installs
SPATIALITE = os.environ.get("SPATIALITE_PATH", "/opt/homebrew/lib/mod_spatialite")


class SpatiaLiteConnection(sqlite3.Connection):
    def load_extension(self, name):
        self.enable_load_extension(True)
        super().load_extension(SPATIALITE)


_original_connect = sqlite3.connect


def connect_with_spatialite(*args, **kwargs):
    return _original_connect(*args, factory=SpatiaLiteConnection, **kwargs)


sqlite3.connect = connect_with_spatialite

#---- end of fixes

from unweaver.build.build_graph import build_graph  #noqa: E402 (imported after the fixes on purpose)
from unweaver.constants import DB_PATH
from unweaver.exceptions import NoPathError
from unweaver.geojson import makePointFeature
from unweaver.graphs import DiGraphGPKG
from unweaver.shortest_paths.shortest_path import shortest_path_multi, waypoint_nodes
from unweaver.utils import haversine
from unweaver.weight import precalculate_weight

STUB_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stub_data.osm")
WEIGHT_COLUMN = "_weight_distance"  #where build() saves each edge's weight in graph.gpkg


def get_data(osm_path=STUB_DATA):
    """Read an OSM XML file (the stub data by default). Returns (nodes, ways):
    nodes is {node id: (lon, lat)} and ways is {way id: [node ids in order]}"""
    root = ET.parse(osm_path).getroot()

    nodes = {}
    for node in root.findall("node"):
        nodes[int(node.get("id"))] = (float(node.get("lon")), float(node.get("lat")))

    ways = {}
    for way in root.findall("way"):
        ways[int(way.get("id"))] = [int(nd.get("ref")) for nd in way.findall("nd")]

    return nodes, ways


def weight(u, v, edge):
    """The weight of the edge from node u to node v. edge holds the edge's properties.
    A stub for now: the edge's length in meters"""
    return edge["length"]


def cost_fun_generator(G):
    #Unweaver asks for a function that, given the graph, returns the weight function

    #TODO this still needs to be implemeted with the proper data
    return weight


def build(nodes, ways, project_dir="project", precision=7):
    """Build an Unweaver graph from get_data()'s nodes and ways in project_dir, with every edge weighted
    by weight(). Returns the graph"""
    layers = os.path.join(project_dir, "layers")
    os.makedirs(layers, exist_ok=True)
    with open(os.path.join(layers, "paths.geojson"), "w") as f:
        json.dump(ways_to_geojson(nodes, ways), f)

    #Unweaver rounds each line's end points to `precision` decimals: ends that round to the same
    #point become the same node. it saves the graph in project_dir/graph.gpkg with R-tree indexes
    build_graph(project_dir, precision=precision)

    G = DiGraphGPKG(path=os.path.join(project_dir, DB_PATH))
    precalculate_weight(G, WEIGHT_COLUMN, cost_fun_generator)
    return G


def ways_to_geojson(nodes, ways):
    """The ways as GeoJSON lines for Unweaver. Unweaver only connects lines at their ends, so each way
    is split at every node it shares with another way"""
    times_used = {}
    for node_refs in ways.values():
        for ref in node_refs:
            times_used[ref] = times_used.get(ref, 0) + 1

    features = []
    for way_id, node_refs in ways.items():
        node_refs = [ref for ref in node_refs if ref in nodes]
        piece = node_refs[:1]
        for i in range(1, len(node_refs)):
            ref = node_refs[i]
            piece.append(ref)
            if times_used[ref] > 1 or i == len(node_refs) - 1:
                coordinates = [list(nodes[r]) for r in piece]
                features.append({
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coordinates},
                    "properties": {"length": haversine(coordinates), "osm_way_id": way_id},
                })
                piece = [ref]  #the next piece starts where this one ended

    return {"type": "FeatureCollection", "features": features}


def shortest_path(G, start, end):
    """Shortest path between two (lon, lat) points on the graph build() returned.
    Returns {"status": "Ok", "total_cost", "nodes", "edges"}, or {"status": "InvalidWaypoint"} when a
    point is more than 30 m from every edge, or {"status": "NoPath"} when they aren't connected"""
    waypoints = [makePointFeature(start[0], start[1]), makePointFeature(end[0], end[1])]

    def saved_weight(u, v, edge):
        return edge.get(WEIGHT_COLUMN)  #the weight build() worked out, so nothing is recalculated

    graph_nodes = waypoint_nodes(G, waypoints, saved_weight)
    if any(node is None for node in graph_nodes):
        return {"status": "InvalidWaypoint"}

    #when start or end lands partway along an edge, Unweaver cuts the edge in two at a temporary node.
    #the pieces keep the whole edge's saved weight and get a length scaled in degrees, not meters,
    #so their length and weight are worked out again
    temporary_nodes = {node.n for node in graph_nodes if node.edges_in is not None}
    join_on_same_edge(*graph_nodes)

    def edge_cost(u, v, edge):
        if u in temporary_nodes or v in temporary_nodes:
            piece = dict(edge)
            piece["length"] = haversine(edge["geom"]["coordinates"])
            return weight(u, v, piece)
        return saved_weight(u, v, edge)

    try:
        cost, path, edges = shortest_path_multi(G, graph_nodes, edge_cost)
    except NoPathError:
        return {"status": "NoPath"}
    return {"status": "Ok", "total_cost": cost, "nodes": path, "edges": edges}


def join_on_same_edge(start, end):
    """If start and end were both cut into the same edge, add the piece of edge between them.
    Unweaver leaves it out (a FIXME in its code), so the route would go to the edge's end and back"""
    if start.edges_out is None or end.edges_out is None:
        return
    #edges_out holds the two pieces of the cut edge, as (temporary node, node at one end, edge)
    start_edge = {node for _, node, _ in start.edges_out}
    end_edge = {node for _, node, _ in end.edges_out}
    if start_edge != end_edge:
        return

    #start's two pieces run from start to each end of the edge. end lies partway along one of them
    for _, _, edge in start.edges_out:
        line = shape(edge["geom"])
        distance = line.project(end.geometry)
        if 0 < distance < line.length:
            forward = dict(edge)
            forward["geom"] = mapping(substring(line, 0, distance))
            backward = dict(edge)
            backward["geom"] = mapping(substring(line, distance, 0))
            end.edges_in = list(end.edges_in) + [(start.n, end.n, forward)]
            end.edges_out = list(end.edges_out) + [(end.n, start.n, backward)]
            return


if __name__ == "__main__":
    nodes, ways = get_data()
    G = build(nodes, ways, "project")
    print(f"built a graph with {G.number_of_nodes()} nodes and {G.size()} edges")

    start, end = nodes[441366167], nodes[11098408580]
    route = shortest_path(G, start, end)
    print(f"{route['status']}: {route['total_cost']:.1f} m through {len(route['nodes'])} nodes")
