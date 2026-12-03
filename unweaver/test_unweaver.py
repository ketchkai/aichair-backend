"""
tests for unweaver.py on stub_data.osm, 9 real connected OSM ways read by get_data()

    python -m unittest discover -s unweaver -v
"""

import itertools
import math
import os
import sqlite3
import tempfile
import unittest

import unweaver


def all_pairs_distances(nodes, ways):
    """shortest distances between every pair of OSM nodes on the ways, worked out straight from the
    OSM data with Floyd-Warshall, so it shares no code with build() or shortest_path()"""
    ids = sorted({r for refs in ways.values() for r in refs})
    dist = {(a, b): 0.0 if a == b else math.inf for a in ids for b in ids}
    for refs in ways.values():
        for a, b in zip(refs, refs[1:]):
            d = unweaver.distance_m(nodes[a], nodes[b])
            dist[a, b] = dist[b, a] = min(dist[a, b], d)
    for k, i, j in itertools.product(ids, ids, ids):
        if dist[i, k] + dist[k, j] < dist[i, j]:
            dist[i, j] = dist[i, k] + dist[k, j]
    return ids, dist


class UnweaverTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.nodes, self.ways = unweaver.get_data()
        self.gpkg = unweaver.build(self.nodes, self.ways, os.path.join(self.dir, "stub.gpkg"))

    def query(self, sql):
        with sqlite3.connect(self.gpkg) as conn:
            return conn.execute(sql).fetchall()

    def test_get_data(self):
        self.assertEqual((len(self.nodes), len(self.ways)), (20, 9))
        # every node a way uses is there
        self.assertTrue(all(r in self.nodes for refs in self.ways.values() for r in refs))

    def test_build(self):
        self.assertEqual(self.query("SELECT count(*) FROM nodes"), [(20,)])
        self.assertEqual(self.query("SELECT count(*) FROM edges"), [(20,)])  # one per pair of consecutive nodes
        self.assertEqual(self.query("SELECT count(*) FROM rtree_nodes_geom"), [(20,)])
        for cost, reverse_cost in self.query("SELECT cost, reverse_cost FROM edges"):
            self.assertGreater(cost, 0)
            self.assertEqual(cost, reverse_cost)  # the stub weight is distance, the same both ways

    def test_every_route_is_shortest(self):
        # all 380 start/end pairs: each route is a real chain of edges, and its cost matches the
        # shortest distance worked out independently
        ids, expected = all_pairs_distances(self.nodes, self.ways)
        edges = {frozenset((s, t)): c for s, t, c in self.query("SELECT source, target, cost FROM edges")}
        for a, b in itertools.permutations(ids, 2):
            path = unweaver.shortest_path(self.gpkg, self.nodes[a], self.nodes[b])
            self.assertIsNotNone(path, msg=(a, b))
            self.assertEqual(path["coordinates"][0], list(self.nodes[a]))
            self.assertEqual(path["coordinates"][-1], list(self.nodes[b]))
            steps = [frozenset(step) for step in zip(path["nodes"], path["nodes"][1:])]
            self.assertTrue(all(step in edges for step in steps), msg=(a, b))
            self.assertAlmostEqual(path["cost"], sum(edges[step] for step in steps))
            self.assertAlmostEqual(path["cost"], expected[a, b], places=6, msg=(a, b))

    def test_rounding_merges_nodes(self):
        # two ways whose ends are separate OSM nodes 2 mm apart join at 7 decimals, not at 9
        nodes = {1: (-122.486, 48.734), 2: (-122.485, 48.734), 3: (-122.48500003, 48.734), 4: (-122.484, 48.734)}
        ways = {10: [1, 2], 11: [3, 4]}
        joined = unweaver.build(nodes, ways, os.path.join(self.dir, "joined.gpkg"), precision=7)
        apart = unweaver.build(nodes, ways, os.path.join(self.dir, "apart.gpkg"), precision=9)
        self.assertEqual(len(unweaver.shortest_path(joined, nodes[1], nodes[4])["nodes"]), 3)
        self.assertIsNone(unweaver.shortest_path(apart, nodes[1], nodes[4]))

    def test_snaps_to_nearest_node(self):
        lon, lat = self.nodes[441366167]
        path = unweaver.shortest_path(self.gpkg, (lon + 0.00003, lat + 0.00002), (lon, lat))  # ~3 m away
        self.assertEqual(path["coordinates"], [[lon, lat]])
        self.assertEqual(path["cost"], 0)


if __name__ == "__main__":
    unittest.main()
