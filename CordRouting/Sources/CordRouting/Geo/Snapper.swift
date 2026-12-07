import Foundation

/// A point attached to the graph: a position on an edge (FORMAT.md §12).
public struct SnapResult: Sendable, Hashable {
    /// Tile whose EDGE record was matched (for cross-tile edges either copy may be returned).
    public var tile: TileID
    public var edge: Int
    /// Segment index `j` within the edge geometry and parameter `t ∈ [0,1]` on it.
    public var segment: Int
    public var t: Double
    /// Distance from the query point to the edge, metres.
    public var distance: Double
    /// The projected point on the edge.
    public var point: Coordinate

    /// Position along the geometry as a fractional point index in `0 ... geomCount-1`.
    public var position: Double { Double(segment) + t }
}

enum Snapper {
    /// Nearest acceptable edge within `maxDistance` across the point's tile and the neighbours
    /// closer than `maxDistance`. Tiles the store does not have are appended to `missing`.
    static func nearest(store: TileStore, point: Coordinate, maxDistance: Double,
                        missing: inout Set<TileID>,
                        accept: (CRDGTile, Int) -> Bool) throws -> SnapResult? {
        guard let home = TileID(point) else { return nil }
        let cosLat = cos(point.lat * Geo.radPerDeg)
        var best: SnapResult?
        for dy in -1...1 {
            for dx in -1...1 {
                guard let id = TileID(tx: home.tx + dx, ty: home.ty + dy) else { continue }
                // distance from point to the tile's bbox
                let ex = max(0, Double(id.tx) - point.lon, point.lon - Double(id.tx + 1)) * Geo.metersPerDegree * cosLat
                let ey = max(0, Double(id.ty) - point.lat, point.lat - Double(id.ty + 1)) * Geo.metersPerDegree
                let boxDist = (ex * ex + ey * ey).squareRoot()
                guard boxDist <= min(maxDistance, best?.distance ?? .infinity) else { continue }
                guard let tile = try store.tile(id) else {
                    if store.isDownloadable(id) || id == home { missing.insert(id) }
                    continue
                }
                if let r = nearestInTile(tile, point: point, maxDistance: min(maxDistance, best?.distance ?? .infinity),
                                         accept: accept),
                   best == nil || r.distance < best!.distance {
                    best = r
                }
            }
        }
        return best
    }

    /// Ring search over the tile's grid index (FORMAT.md §12).
    static func nearestInTile(_ tile: CRDGTile, point: Coordinate, maxDistance: Double,
                              accept: (CRDGTile, Int) -> Bool) -> SnapResult? {
        let h = tile.header
        guard tile.edgeCount > 0 else { return nil }
        let cols = Int(h.gridCols), rows = Int(h.gridRows)
        let (c0, r0) = tile.cell(lonE7: point.lonE7, latE7: point.latE7)
        let cosLat = cos(point.lat * Geo.radPerDeg)
        let m = Geo.metersPerDegree
        let cellW = Double(h.maxLonE7 - h.minLonE7) / 1e7 / Double(cols) * m * cosLat
        let cellH = Double(h.maxLatE7 - h.minLatE7) / 1e7 / Double(rows) * m
        let cellMin = min(cellW, cellH)
        var seen = Set<Int>()
        var best: (e: Int, d2: Double, j: Int, t: Double)?
        var ring = 0
        while true {
            for r in (r0 - ring)...(r0 + ring) where r >= 0 && r < rows {
                for c in (c0 - ring)...(c0 + ring) where c >= 0 && c < cols {
                    if max(abs(r - r0), abs(c - c0)) != ring { continue }
                    let k = r * cols + c
                    for q in tile.gridOffset(k)..<tile.gridOffset(k + 1) {
                        let e = tile.gridEntry(q)
                        guard seen.insert(e).inserted, accept(tile, e) else { continue }
                        let (d2, j, t) = pointEdgeDistance2(tile, e, point, cosLat)
                        if best == nil || d2 < best!.d2 { best = (e, d2, j, t) }
                    }
                }
            }
            let bound = Double(ring) * cellMin
            if let b = best, b.d2.squareRoot() <= bound { break }
            if bound > maxDistance || ring > max(cols, rows) { break }
            ring += 1
        }
        guard let b = best, b.d2.squareRoot() <= maxDistance else { return nil }
        let s = tile.edgeGeomStart(b.e) + b.j
        let lon = Double(tile.pointLonE7(s)) / 1e7 + b.t * Double(tile.pointLonE7(s + 1) - tile.pointLonE7(s)) / 1e7
        let lat = Double(tile.pointLatE7(s)) / 1e7 + b.t * Double(tile.pointLatE7(s + 1) - tile.pointLatE7(s)) / 1e7
        return SnapResult(tile: tile.id, edge: b.e, segment: b.j, t: b.t, distance: b.d2.squareRoot(),
                          point: Coordinate(lon: lon, lat: lat))
    }

    /// Squared distance (local equirectangular projection around the point), segment index, t.
    static func pointEdgeDistance2(_ tile: CRDGTile, _ e: Int, _ p: Coordinate, _ cosLat: Double)
        -> (Double, Int, Double) {
        let s = tile.edgeGeomStart(e), n = tile.edgeGeomCount(e)
        let m = Geo.metersPerDegree
        var bestD2 = Double.infinity, bestJ = 0, bestT = 0.0
        var ax = (Double(tile.pointLonE7(s)) / 1e7 - p.lon) * m * cosLat
        var ay = (Double(tile.pointLatE7(s)) / 1e7 - p.lat) * m
        for j in 0..<(n - 1) {
            let bx = (Double(tile.pointLonE7(s + j + 1)) / 1e7 - p.lon) * m * cosLat
            let by = (Double(tile.pointLatE7(s + j + 1)) / 1e7 - p.lat) * m
            let dx = bx - ax, dy = by - ay
            let l2 = dx * dx + dy * dy
            var t = l2 > 0 ? -(ax * dx + ay * dy) / l2 : 0
            t = min(max(t, 0), 1)
            let qx = ax + t * dx, qy = ay + t * dy
            let d2 = qx * qx + qy * qy
            if d2 < bestD2 { bestD2 = d2; bestJ = j; bestT = t }
            ax = bx; ay = by
        }
        return (bestD2, bestJ, bestT)
    }
}
