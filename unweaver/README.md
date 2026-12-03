# unweaver
Unweaver code from our old version. 
We didn't finish connecting it to our actual data so the weight function is incomplete and would need
to be connected to other parts of the code by a future user.

## assumptions about the data

`stub_data.osm` meets all of these, so the tests don't show what happens when the data doesn't.

### format

1. THE DATA IS OSM XML: `get_data()` only reads `<node id lat lon>` and `<way><nd ref>` elements. Overpass JSON and `.pbf` files won't load.
2. COORDINATES ARE WGS84 LON/LAT WITH 7 DECIMALS: at the default precision of 7, rounding changes nothing in the stub, so merging nodes is only tested with two made-up nodes 2 mm apart.
3. EVERYTHING IN THE FILE IS CURRENT: elements marked `visible="false"` or `action="delete"` (from JOSM edits) are treated like any other.

### content

4. EVERY WAY IS A WALKABLE PATH: `get_data()` throws away tags, so every way becomes edges. a real OSM extract also has buildings, parking lots and roads, and those would all become paths (routes would run along building walls).
5. EVERY NODE A WAY USES IS IN THE FILE: if one is missing, `build()` skips it and joins the nodes on either side with a straight edge, a shortcut that doesn't exist. extracts cut out by a bounding box often have missing nodes at the edges.
6. NODES THAT AREN'T ON A WAY DON'T MATTER: they're dropped.

### network shape

7. EVERYTHING IS ONE CONNECTED NETWORK: real data has separate islands, and a start point can snap onto one that doesn't connect to the end, so the result is `None` even when a path exists nearby.
8. EVERY PATH CAN BE WALKED IN BOTH DIRECTIONS: `oneway` isn't read.
9. THE GROUND IS FLAT: there's no elevation data, and `weight()` is just distance, so incline is untested.
10. ANY POINT IS CLOSE ENOUGH TO SNAP: there's no maximum snap distance, so a start point 10 km away still snaps to the nearest node.

### size

11. THE NETWORK IS TINY: `shortest_path()` loads every edge and node from the GeoPackage on every query. that's instant for 20 edges but will be slow for a whole campus or city.
