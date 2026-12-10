"""
tests for unweaver_open.py on stub_data.osm, 9 real connected OSM ways read by get_data()

    unweaver/.venv/bin/python -m unittest discover -s unweaver -v
"""

import itertools
import math
import os
import tempfile
import unittest

import unweaver_open
from unweaver.utils import haversine


def all_pairs_distances(nodes, ways):
    """shortest distances between every pair of OSM nodes on the ways, worked out straight from the
    OSM data with Floyd-Warshall, so it shares no code with build() or shortest_path()"""
    ids = sorted({r for refs in ways.values() for r in refs})
    dist = {(a, b): 0.0 if a == b else math.inf for a in ids for b in ids}
    for refs in ways.values():
        for a, b in zip(refs, refs[1:]):
            d = haversine([list(nodes[a]), list(nodes[b])])
            dist[a, b] = dist[b, a] = min(dist[a, b], d)
    for k in ids:
        for i in ids:
            for j in ids:
                if dist[i, k] + dist[k, j] < dist[i, j]:
                    dist[i, j] = dist[i, k] + dist[k, j]
    return ids, dist


class UnweaverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = tmp.name
        cls.nodes, cls.ways = unweaver_open.get_data()
        cls.G = unweaver_open.build(cls.nodes, cls.ways, os.path.join(cls.dir, "stub"))

    def test_get_data(self):
        self.assertEqual((len(self.nodes), len(self.ways)), (20, 9))
        #every node a way uses is there
        self.assertTrue(all(r in self.nodes for refs in self.ways.values() for r in refs))

    def test_build(self):
        #Unweaver only keeps the nodes where lines end or meet, and adds every edge in both directions
        self.assertEqual((self.G.number_of_nodes(), self.G.size()), (15, 30))
        for u, v, edge in self.G.iter_edges():
            self.assertGreater(edge[unweaver_open.WEIGHT_COLUMN], 0)
            self.assertEqual(edge[unweaver_open.WEIGHT_COLUMN], self.G[v][u][unweaver_open.WEIGHT_COLUMN])

    def test_every_route_is_shortest(self):
        #all 380 start/end pairs of OSM nodes, including ones partway along an edge and pairs on the
        #same edge: each route's cost matches the shortest distance worked out independently
        ids, expected = all_pairs_distances(self.nodes, self.ways)
        for a, b in itertools.permutations(ids, 2):
            route = unweaver_open.shortest_path(self.G, self.nodes[a], self.nodes[b])
            self.assertEqual(route["status"], "Ok", msg=(a, b))
            self.assertAlmostEqual(route["total_cost"], expected[a, b], places=6, msg=(a, b))

    def test_rounding_merges_nodes(self):
        #two ways whose ends are separate OSM nodes 2 mm apart join at 7 decimals, not at 9
        nodes = {1: (-122.486, 48.734), 2: (-122.485, 48.734), 3: (-122.48500003, 48.734), 4: (-122.484, 48.734)}
        ways = {10: [1, 2], 11: [3, 4]}
        joined = unweaver_open.build(nodes, ways, os.path.join(self.dir, "joined"), precision=7)
        apart = unweaver_open.build(nodes, ways, os.path.join(self.dir, "apart"), precision=9)
        self.assertEqual(unweaver_open.shortest_path(joined, nodes[1], nodes[4])["status"], "Ok")
        self.assertEqual(unweaver_open.shortest_path(apart, nodes[1], nodes[4])["status"], "NoPath")

    def test_snapping(self):
        lon, lat = self.nodes[441366167]
        near = unweaver_open.shortest_path(self.G, (lon + 0.00003, lat + 0.00002), (lon, lat))  #~3 m away
        self.assertEqual(near["status"], "Ok")
        self.assertLess(near["total_cost"], 4)
        far = unweaver_open.shortest_path(self.G, (lon + 0.01, lat), (lon, lat))  #~700 m away
        self.assertEqual(far["status"], "InvalidWaypoint")


if __name__ == "__main__":
    unittest.main()
