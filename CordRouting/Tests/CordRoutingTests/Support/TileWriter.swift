import Foundation
@testable import CordRouting

/// Test-only CRDG writer, written from FORMAT.md, to build synthetic graphs in code.
/// Nodes go to the tile containing them; an edge is written into the tiles of both ends (§1).
struct SynthGraph {
    struct Node {
        var lon: Double, lat: Double, ele: Double?
        var flags: UInt16 = 0
    }
    struct Edge {
        var a: Int, b: Int
        /// intermediate geometry points (lon, lat, ele)
        var via: [(Double, Double, Double?)] = []
        var attr: WayAttributes = WayAttributes(highway: Enums.Highway.path)
    }

    var nodes: [Node] = []
    var edges: [Edge] = []
    var datasetID: UInt64 = 0x1234_5678_9abc_def0
    var grid: UInt16 = 8

    @discardableResult
    mutating func node(_ lon: Double, _ lat: Double, ele: Double? = 1000, flags: UInt16 = 0) -> Int {
        nodes.append(Node(lon: lon, lat: lat, ele: ele, flags: flags))
        return nodes.count - 1
    }

    mutating func edge(_ a: Int, _ b: Int, via: [(Double, Double, Double?)] = [], _ attr: WayAttributes = WayAttributes(highway: Enums.Highway.path)) {
        edges.append(Edge(a: a, b: b, via: via, attr: attr))
    }

    static func e7(_ v: Double) -> Int32 { Int32((v * 1e7).rounded()) }
    static func tileOf(_ n: Node) -> TileID { TileID(lonE7: e7(n.lon), latE7: e7(n.lat))! }

    /// All tiles of the graph as file bytes.
    func build() -> [TileID: Data] {
        var tileNodes: [TileID: [Int]] = [:]
        for (i, n) in nodes.enumerated() { tileNodes[Self.tileOf(n), default: []].append(i) }
        var localIndex = [Int](repeating: 0, count: nodes.count)
        for (_, list) in tileNodes { for (k, i) in list.enumerated() { localIndex[i] = k } }
        var tileEdges: [TileID: [Int]] = [:]
        for (ei, e) in edges.enumerated() {
            let ta = Self.tileOf(nodes[e.a]), tb = Self.tileOf(nodes[e.b])
            tileEdges[ta, default: []].append(ei)
            if tb != ta { tileEdges[tb, default: []].append(ei) }
        }
        var out: [TileID: Data] = [:]
        for t in Set(tileNodes.keys).union(tileEdges.keys) {
            out[t] = buildTile(t, nodeIdx: tileNodes[t] ?? [], edgeIdx: tileEdges[t] ?? [], localIndex: localIndex)
        }
        return out
    }

    private func buildTile(_ t: TileID, nodeIdx: [Int], edgeIdx: [Int], localIndex: [Int]) -> Data {
        var nlon: [Int32] = [], nlat: [Int32] = [], nele: [Int16] = [], nflg: [UInt16] = []
        for i in nodeIdx {
            let n = nodes[i]
            nlon.append(Self.e7(n.lon)); nlat.append(Self.e7(n.lat))
            nele.append(n.ele.map { Int16(($0 * 2).rounded()) } ?? -32768); nflg.append(n.flags)
        }
        var attrs: [WayAttributes] = []
        var edgeBytes = Data(), plon: [Int32] = [], plat: [Int32] = [], pele: [Int16] = []
        var adjacency: [[UInt32]] = Array(repeating: [], count: nodeIdx.count)
        var cells: [[UInt32]] = Array(repeating: [], count: Int(grid) * Int(grid))
        let minLon = Int64(t.tx) * 10_000_000, minLat = Int64(t.ty) * 10_000_000
        func cell(_ lo: Int32, _ la: Int32) -> (Int, Int) {
            let c = (Int64(lo) - minLon) * Int64(grid) / 10_000_000, r = (Int64(la) - minLat) * Int64(grid) / 10_000_000
            return (Int(min(max(c, 0), Int64(grid) - 1)), Int(min(max(r, 0), Int64(grid) - 1)))
        }
        for (k, ei) in edgeIdx.enumerated() {
            let e = edges[ei]
            let na = nodes[e.a], nb = nodes[e.b]
            let ta = Self.tileOf(na), tb = Self.tileOf(nb)
            let pts: [(Double, Double, Double?)] = [(na.lon, na.lat, na.ele)] + e.via + [(nb.lon, nb.lat, nb.ele)]
            let gs = UInt32(plon.count)
            var length = 0.0, maxUp = 0.0, maxDown = 0.0
            for (q, p) in pts.enumerated() {
                plon.append(Self.e7(p.0)); plat.append(Self.e7(p.1))
                pele.append(p.2.map { Int16(($0 * 2).rounded()) } ?? -32768)
                if q > 0 {
                    let d = Geo.distanceE7(plon[plon.count - 2], plat[plat.count - 2], plon.last!, plat.last!)
                    length += d
                    if let e0 = pts[q - 1].2, let e1 = p.2, d > 0 {
                        maxUp = max(maxUp, (e1 - e0) / d * 1000); maxDown = max(maxDown, (e0 - e1) / d * 1000)
                    }
                }
            }
            let profile = pts.compactMap(\.2)
            let gain = RouteBuilder.filteredAscent(profile, hysteresis: 5)
            let loss = RouteBuilder.filteredAscent(profile.reversed(), hysteresis: 5)
            let ai: Int
            if let i = attrs.firstIndex(of: e.attr) { ai = i } else { attrs.append(e.attr); ai = attrs.count - 1 }
            var rec = Data()
            func put<T>(_ v: T) { withUnsafeBytes(of: v) { rec.append(contentsOf: $0) } }
            put(UInt32(localIndex[e.a]).littleEndian); put(UInt32(localIndex[e.b]).littleEndian)
            put(ta.rawValue.littleEndian); put(tb.rawValue.littleEndian)
            put(gs.littleEndian); put(UInt16(pts.count).littleEndian); put(UInt16(ai).littleEndian)
            put(Float(length)); put(Float(gain)); put(Float(loss))
            put(UInt16(min(65535, maxUp.rounded()))); put(UInt16(min(65535, maxDown.rounded())))
            put(UInt16(ta != tb ? 4 : 0)); put(UInt16(0))
            precondition(rec.count == 40)
            edgeBytes.append(rec)
            if ta == t { adjacency[localIndex[e.a]].append(UInt32(k) << 1) }
            if tb == t { adjacency[localIndex[e.b]].append(UInt32(k) << 1 | 1) }
            var reg = Set<Int>()
            for q in 0..<(pts.count - 1) {
                let i0 = Int(gs) + q
                let (c0, r0) = cell(plon[i0], plat[i0]), (c1, r1) = cell(plon[i0 + 1], plat[i0 + 1])
                for r in min(r0, r1)...max(r0, r1) { for c in min(c0, c1)...max(c0, c1) { reg.insert(r * Int(grid) + c) } }
            }
            for c in reg { cells[c].append(UInt32(k)) }
        }
        var nadj: [UInt32] = [0], adje: [UInt32] = []
        for list in adjacency { adje += list.sorted(); nadj.append(UInt32(adje.count)) }
        var grdo: [UInt32] = [0], grde: [UInt32] = []
        for list in cells { grde += list.sorted(); grdo.append(UInt32(grde.count)) }
        var attrBytes = Data()
        for a in attrs {
            attrBytes.append(contentsOf: [a.highway, a.sacScale, a.trailVisibility, a.surface, a.tracktype, a.smoothness,
                                          a.foot, a.access, a.viaFerrataScale, a.hikingRoutes, a.incline, a.flags.rawValue,
                                          0, 0, 0, 0])
        }
        func bytes<T>(_ a: [T]) -> Data { a.withUnsafeBytes { Data($0) } }
        let sections: [(String, Int, Int, Data)] = [
            ("NLON", 4, nlon.count, bytes(nlon)), ("NLAT", 4, nlat.count, bytes(nlat)),
            ("NELE", 2, nele.count, bytes(nele)), ("NFLG", 2, nflg.count, bytes(nflg)),
            ("NADJ", 4, nadj.count, bytes(nadj)), ("ADJE", 4, adje.count, bytes(adje)),
            ("EDGE", 40, edgeIdx.count, edgeBytes), ("PLON", 4, plon.count, bytes(plon)),
            ("PLAT", 4, plat.count, bytes(plat)), ("PELE", 2, pele.count, bytes(pele)),
            ("ATTR", 16, attrs.count, attrBytes), ("GRDO", 4, grdo.count, bytes(grdo)), ("GRDE", 4, grde.count, bytes(grde)),
        ]
        let tableOff = 128
        var off = (tableOff + sections.count * 24 + 7) / 8 * 8
        var table = Data(), body = Data()
        let bodyStart = off
        for (tag, es, count, d) in sections {
            table.append(contentsOf: Array(tag.utf8))
            withUnsafeBytes(of: UInt32(es).littleEndian) { table.append(contentsOf: $0) }
            withUnsafeBytes(of: UInt64(off).littleEndian) { table.append(contentsOf: $0) }
            withUnsafeBytes(of: UInt64(count).littleEndian) { table.append(contentsOf: $0) }
            body.append(d)
            let pad = (8 - body.count % 8) % 8
            body.append(Data(count: pad))
            off = bodyStart + body.count
        }
        let fileSize = bodyStart + body.count
        var h = Data()
        func hp<T>(_ v: T) { withUnsafeBytes(of: v) { h.append(contentsOf: $0) } }
        h.append(contentsOf: Array("CRDG".utf8))
        hp(UInt16(1)); hp(UInt16(0)); hp(UInt32(128)); hp(UInt32(0))
        hp(t.rawValue); hp(Int16(t.tx)); hp(Int16(t.ty)); hp(UInt16(sections.count))
        hp(Int32(minLon)); hp(Int32(minLat)); hp(Int32(minLon + 10_000_000)); hp(Int32(minLat + 10_000_000))
        hp(Int64(0)); hp(Int64(1_780_000_000)); hp(datasetID)
        hp(UInt32(nodeIdx.count)); hp(UInt32(edgeIdx.count)); hp(UInt32(adje.count)); hp(UInt32(plon.count))
        hp(UInt32(attrs.count)); hp(grid); hp(grid); hp(UInt32(grde.count))
        hp(UInt16(500)); hp(UInt16(400)); hp(UInt64(fileSize)); hp(UInt32(tableOff)); hp(UInt16(150)); hp(UInt16(600))
        h.append(Data(count: 16))
        precondition(h.count == 128)
        var file = h + table
        file.append(Data(count: bodyStart - file.count))
        file.append(body)
        precondition(file.count == fileSize)
        return file
    }

    func router(dropping: Set<TileID> = []) -> Router {
        Router(provider: InMemoryTileProvider(tiles: build().filter { !dropping.contains($0.key) }))
    }
}

/// Fixture directory (FORMAT.md §15 test tiles generated by pipeline/tests/conftest.py).
enum Fixtures {
    static var formatExample: URL {
        Bundle.module.resourceURL!.appendingPathComponent("Fixtures/format_example")
    }

    /// Real Zailiysky Alatau tiles: $CORD_TILES or ../pipeline/build/zailiysky_alatau relative to the package.
    static var realTiles: URL? {
        if let p = ProcessInfo.processInfo.environment["CORD_TILES"] { return URL(fileURLWithPath: p) }
        let pkg = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        let u = pkg.deletingLastPathComponent().appendingPathComponent("pipeline/build/zailiysky_alatau")
        return FileManager.default.fileExists(atPath: u.appendingPathComponent("manifest.json").path) ? u : nil
    }
}
