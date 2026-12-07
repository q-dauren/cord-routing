import Foundation
import Testing
@testable import CordRouting

private typealias H = Enums.Highway

private func C(_ lon: Double, _ lat: Double) -> Coordinate { Coordinate(lon: lon, lat: lat) }

private func route(_ g: SynthGraph, _ from: Coordinate, _ to: Coordinate, via: [Coordinate] = [],
                   _ p: RoutingProfile = .cordMountain, dropping: Set<TileID> = []) throws -> Route {
    try g.router(dropping: dropping).routeSync(RouteRequest(from: from, to: to, via: via, profile: p))
}

/// Does the route line pass within `tol` metres of `c`?
private func passes(_ r: Route, _ c: Coordinate, tol: Double = 1) -> Bool {
    r.coordinates.contains { Geo.distance($0.coordinate, c) < tol }
}

private func expectError(_ code: String, _ body: () throws -> Void) {
    do {
        try body()
        Issue.record("expected error \(code)")
    } catch let e as RoutingError {
        #expect(e.code == code, "got \(e)")
    } catch {
        Issue.record("unexpected \(error)")
    }
}

@Suite("Search on synthetic graphs")
struct SearchTests {
    /// A ─ B ─ C (short), A ─ D ─ E ─ C (long detour), all flat paths.
    func twoPaths(short: WayAttributes = WayAttributes(highway: H.path, sacScale: 2, hikingRoutes: 8),
                  bFlags: UInt16 = 0, withDetour: Bool = true) -> SynthGraph {
        var g = SynthGraph()
        let a = g.node(76.90, 43.10), b = g.node(76.91, 43.10, flags: bFlags), c = g.node(76.92, 43.10)
        let path = WayAttributes(highway: H.path, sacScale: 2, hikingRoutes: 8)
        g.edge(a, b, short); g.edge(b, c, path)
        if withDetour {
            let d = g.node(76.90, 43.11), e = g.node(76.92, 43.11)
            g.edge(a, d, path); g.edge(d, e, path); g.edge(e, c, path)
        }
        return g
    }

    @Test("shortest path is chosen and the line runs through B")
    func shortest() throws {
        let r = try route(twoPaths(), C(76.90, 43.10), C(76.92, 43.10))
        #expect(passes(r, C(76.91, 43.10)))
        let ab = Geo.distance(C(76.90, 43.10), C(76.92, 43.10))
        #expect(abs(r.stats.lengthM - ab) < 0.5)
        #expect(r.legs.count == 1 && r.waypoints.allSatisfy { $0.distanceM < 0.5 })
        #expect(r.segments.first?.highway == "path" && r.segments.first?.sacScale == 2)
    }

    @Test("forbidden edge is avoided: cord max_sac_scale and BRouter soft SAC limit")
    func forbiddenDetour() throws {
        let t5 = WayAttributes(highway: H.path, sacScale: 5, hikingRoutes: 8)
        let g = twoPaths(short: t5)
        let cord = try route(g, C(76.90, 43.10), C(76.92, 43.10))
        #expect(!passes(cord, C(76.91, 43.10)) && passes(cord, C(76.90, 43.11)))
        let brf = try route(g, C(76.90, 43.10), C(76.92, 43.10), .hikingMountain)   // 9000 penalty → detour too
        #expect(passes(brf, C(76.90, 43.11)))
        // without a detour: cord refuses, BRouter port walks it and warns
        var only = twoPaths(short: t5, withDetour: false)
        let s = only.node(76.895, 43.10)
        only.edge(s, 0, WayAttributes(highway: H.path, sacScale: 2, hikingRoutes: 8))
        expectError("no_route") { _ = try route(only, C(76.895, 43.10), C(76.92, 43.10)) }
        // if the only edge at a waypoint is forbidden, the waypoint cannot snap
        expectError("point_too_far") { _ = try route(only, C(76.905, 43.10), C(76.92, 43.10)) }
        let forced = try route(only, C(76.895, 43.10), C(76.92, 43.10), .hikingMountain)
        let kinds = Set(forced.warnings.map(\.kind))
        #expect(kinds.contains(.sacT4Plus) && kinds.contains(.sacAboveLimit))
    }

    @Test("blocked barrier costs 1e6: avoided when possible, used with a warning otherwise")
    func barrier() throws {
        let blocked: UInt16 = UInt16(NodeFlags.barrierBlocksFoot.rawValue) | 1 << 8   // gate
        let off = WayAttributes(highway: H.path)                                        // not a hiking route
        let r = try route(twoPaths(short: off, bFlags: blocked), C(76.90, 43.10), C(76.92, 43.10))
        #expect(!passes(r, C(76.91, 43.10)))
        var g = twoPaths(short: off, bFlags: blocked, withDetour: false)
        g.edges[1].attr = off
        let forced = try route(g, C(76.90, 43.10), C(76.92, 43.10))
        #expect(forced.warnings.contains { $0.kind == .blockedBarrier && $0.detail == "gate" })
        #expect(forced.features.contains { $0.kind == .barrier })
        // on a hiking route the barrier is waived (BRouter nodeaccessgranted)
        let onRoute = try route(twoPaths(bFlags: blocked), C(76.90, 43.10), C(76.92, 43.10))
        #expect(passes(onRoute, C(76.91, 43.10)))
    }

    @Test("elevation: consider_elevation avoids a 300 m hill, hiking-mountain (brf default) goes over it")
    func elevation() throws {
        var g = SynthGraph()
        let a = g.node(76.90, 43.10), hill = g.node(76.91, 43.10, ele: 1300), c = g.node(76.92, 43.10)
        let d = g.node(76.90, 43.104), e = g.node(76.92, 43.104)   // detour 2.5 km vs 1.6 km over the hill
        let p = WayAttributes(highway: H.path, sacScale: 2, hikingRoutes: 8)
        g.edge(a, hill, p); g.edge(hill, c, p); g.edge(a, d, p); g.edge(d, e, p); g.edge(e, c, p)
        let cord = try route(g, C(76.90, 43.10), C(76.92, 43.10))
        #expect(!passes(cord, C(76.91, 43.10)))
        let brf = try route(g, C(76.90, 43.10), C(76.92, 43.10), .hikingMountain)
        #expect(passes(brf, C(76.91, 43.10)))
        #expect(brf.stats.gainM >= 299 && brf.stats.lossM >= 299)
        var withElev = RoutingProfile.hikingMountain
        withElev.considerElevation = true
        let brfElev = try route(g, C(76.90, 43.10), C(76.92, 43.10), withElev)
        #expect(!passes(brfElev, C(76.91, 43.10)))
    }

    /// A (E076) ─ X (E077) ─ B (E076): the only way from A to B goes through the neighbour tile.
    func crossTileGraph() -> SynthGraph {
        var g = SynthGraph()
        let a = g.node(76.99, 43.10), x = g.node(77.01, 43.11), b = g.node(76.99, 43.12)
        g.edge(a, x); g.edge(x, b)
        return g
    }

    @Test("route crosses tile boundaries and loads the neighbour lazily")
    func crossTile() throws {
        let r = try route(crossTileGraph(), C(76.99, 43.10), C(76.99, 43.12))
        #expect(r.search.tilesUsed.map(\.name) == ["E076_N43", "E077_N43"])
        #expect(passes(r, C(77.01, 43.11)))
    }

    @Test("missing tiles are reported with their ids")
    func missingTiles() {
        let e077 = TileID(name: "E077_N43")!
        // needed tile in the middle of the route
        do {
            _ = try route(crossTileGraph(), C(76.99, 43.10), C(76.99, 43.12), dropping: [e077])
            Issue.record("expected missing tiles")
        } catch let e as RoutingError {
            #expect(e == .missingTiles([e077]))
        } catch { Issue.record("\(error)") }
        // goal inside a missing tile
        do {
            _ = try route(crossTileGraph(), C(76.99, 43.10), C(77.01, 43.11), dropping: [e077])
            Issue.record("expected missing tiles")
        } catch let e as RoutingError {
            #expect(e == .missingTiles([e077]))
        } catch { Issue.record("\(error)") }
    }

    @Test("snapping to the middle of an edge, start and goal on the same edge, oneway:foot")
    func snapAndSameEdge() throws {
        var g = SynthGraph()
        let a = g.node(76.90, 43.10), b = g.node(76.94, 43.10)
        var ow = WayAttributes(highway: H.path, sacScale: 2, hikingRoutes: 8)
        ow.flags = .onewayForward          // only a → b
        g.edge(a, b, via: [(76.91, 43.10, 1000), (76.92, 43.10, 1000), (76.93, 43.10, 1000)], ow)
        let s = C(76.915, 43.1005), t = C(76.925, 43.1003)   // ~55 m / 33 m north of the line
        let r = try route(g, s, t, .hikingMountain)
        let along = Geo.distance(C(76.915, 43.10), C(76.925, 43.10))
        #expect(abs(r.stats.lengthM - along) < 1)
        #expect(abs(r.waypoints[0].distanceM - 55.6) < 1)
        #expect(r.coordinates.count == 3)            // snap point, vertex at 76.92, snap point
        // the reverse direction violates oneway:foot=yes: cord respects it (no other way), the brf port ignores it
        expectError("no_route") { _ = try route(g, t, s) }
        #expect(try route(g, t, s, .hikingMountain).stats.lengthM > 800)
        _ = try route(g, s, t)                       // forward is fine with cord
    }

    @Test("via points: legs are glued, coordinates continuous")
    func via() throws {
        let g = twoPaths()
        let r = try route(g, C(76.90, 43.10), C(76.92, 43.10), via: [C(76.92, 43.11)])
        #expect(r.legs.count == 2 && r.waypoints.count == 3)
        #expect(r.legs[0].endIndex == r.legs[1].startIndex)
        #expect(passes(r, C(76.92, 43.11)))
        #expect(abs(r.stats.lengthM - r.legs.map(\.lengthM).reduce(0, +)) < 0.01)
    }

    @Test("point far from any trail: error carries the distance to the nearest trail")
    func tooFar() {
        do {
            _ = try route(twoPaths(), C(76.91, 43.091), C(76.92, 43.10))   // ~1000 m south of B
            Issue.record("expected error")
        } catch let RoutingError.pointTooFarFromTrail(i, radius, d) {
            #expect(i == 0 && radius == 300)
            #expect(abs((d ?? 0) - 1000.8) < 5)
        } catch { Issue.record("\(error)") }
    }

    @Test("A* cost equals Dijkstra on random graphs (admissible, consistent heuristic)")
    func astarMatchesDijkstra() throws {
        var seed = SplitMix(state: 42)
        for trial in 0..<12 {
            let n = 12
            var g = SynthGraph()
            var ids: [[Int]] = []
            for i in 0..<n {
                ids.append((0..<n).map { j in
                    g.node(76.90 + Double(i) * 0.004 + seed.unit() * 0.002, 43.10 + Double(j) * 0.003 + seed.unit() * 0.002,
                           ele: 1000 + seed.unit() * 400)
                })
            }
            for i in 0..<n {
                for j in 0..<n {
                    let attr = WayAttributes(highway: [H.path, H.track, H.footway, H.residential][seed.int(4)],
                                             sacScale: UInt8(seed.int(4)), surface: [0, 2, 15, 21, 22][seed.int(5)],
                                             hikingRoutes: seed.int(3) == 0 ? 8 : 0)
                    if i + 1 < n && seed.unit() < 0.8 { g.edge(ids[i][j], ids[i + 1][j], attr) }
                    if j + 1 < n && seed.unit() < 0.8 { g.edge(ids[i][j], ids[i][j + 1], attr) }
                    if i + 1 < n && j + 1 < n && seed.unit() < 0.3 { g.edge(ids[i][j], ids[i + 1][j + 1], attr) }
                }
            }
            let profile = trial % 2 == 0 ? RoutingProfile.cordMountain : .hikingMountain
            let tiles = g.build()
            let tile = try CRDGTile(data: tiles.values.first!)
            let model = CostModel(profile: profile)
            let costs = model.table(for: tile)
            // Dijkstra over local node indices
            func dijkstra(_ s: Int) -> [Double] {
                var dist = [Double](repeating: .infinity, count: tile.nodeCount)
                var done = [Bool](repeating: false, count: tile.nodeCount)
                dist[s] = 0
                for _ in 0..<tile.nodeCount {
                    var u = -1
                    for v in 0..<tile.nodeCount where !done[v] && (u < 0 || dist[v] < dist[u]) { u = v }
                    if u < 0 || !dist[u].isFinite { break }
                    done[u] = true
                    for q in tile.adjStart(u)..<tile.adjStart(u + 1) {
                        let adj = tile.adjEntry(q), e = Int(adj >> 1), rev = adj & 1 == 1
                        let ce = costs[tile.edgeAttrIndex(e)]
                        if ce.forbidden { continue }
                        let r = tile.edge(e)
                        let v = Int(rev ? r.aNode : r.bNode)
                        let c = model.edgeCost(ce, length: Double(r.length), gain: Double(r.gain(reverse: rev)),
                                               loss: Double(r.loss(reverse: rev)), maxUp: r.maxUp(reverse: rev),
                                               maxDown: r.maxDown(reverse: rev))
                        dist[v] = min(dist[v], dist[u] + c)
                    }
                }
                return dist
            }
            let router = Router(provider: InMemoryTileProvider(tiles: tiles))
            for _ in 0..<6 {
                let s = seed.int(tile.nodeCount), t = seed.int(tile.nodeCount)
                let ref = dijkstra(s)[t]
                do {
                    let r = try router.routeSync(RouteRequest(from: tile.nodeCoordinate(s), to: tile.nodeCoordinate(t),
                                                              profile: profile, snapRadius: 50))
                    // compare only when both ends snapped onto the nodes themselves
                    guard r.waypoints.allSatisfy({ $0.distanceM < 0.01 }) else { continue }
                    #expect(abs(r.stats.cost - ref) <= 1e-6 * max(1, ref), "trial \(trial): A* \(r.stats.cost) vs Dijkstra \(ref)")
                } catch RoutingError.noRoute {
                    #expect(!ref.isFinite, "A* found no route, Dijkstra \(ref)")
                } catch RoutingError.pointTooFarFromTrail {
                    // node only touches forbidden edges: nothing to compare
                }
            }
        }
    }

    @Test("cancellation stops the search")
    func cancellation() async throws {
        var g = SynthGraph()
        let n = 60
        var ids: [[Int]] = []
        for i in 0..<n { ids.append((0..<n).map { j in g.node(76.5 + Double(i) * 0.002, 43.5 + Double(j) * 0.002) }) }
        for i in 0..<n { for j in 0..<n {
            if i + 1 < n { g.edge(ids[i][j], ids[i + 1][j]) }
            if j + 1 < n { g.edge(ids[i][j], ids[i][j + 1]) }
        } }
        let router = g.router()
        let req = RouteRequest(from: C(76.5, 43.5), to: C(76.5 + 0.002 * Double(n - 1), 43.5 + 0.002 * Double(n - 1)))
        _ = try router.routeSync(req)     // completes when not cancelled
        let task = Task { () -> RoutingError? in
            withUnsafeCurrentTask { $0?.cancel() }
            do { _ = try router.routeSync(req); return nil } catch let e as RoutingError { return e } catch { return nil }
        }
        #expect(await task.value == .cancelled)
        let task2 = Task { try await router.route(req) }
        task2.cancel()
        await #expect(throws: (any Error).self) { try await task2.value }
    }

    @Test("exports: GeoJSON and summary JSON parse and are deterministic; GPX has all points")
    func exports() throws {
        let r = try route(twoPaths(), C(76.90, 43.10), C(76.92, 43.10), via: [C(76.92, 43.11)])
        let gj = r.geoJSON()
        #expect(gj == r.geoJSON())
        let obj = try JSONSerialization.jsonObject(with: Data(gj.utf8)) as! [String: Any]
        let feats = obj["features"] as! [[String: Any]]
        #expect(feats.count == 1 + r.segments.count + r.waypoints.count)
        let line = (feats[0]["geometry"] as! [String: Any])["coordinates"] as! [[Double]]
        #expect(line.count == r.coordinates.count && line[0].count == 3)
        let sum = try JSONSerialization.jsonObject(with: Data(r.summaryJSON().render().utf8)) as! [String: Any]
        #expect(sum["schema_version"] as? Int == 1 && sum["status"] as? String == "ok")
        for k in ["length_m", "gain_m", "loss_m", "duration_s", "cost", "legs", "warnings", "waypoints", "search"] {
            #expect(sum[k] != nil, "missing \(k)")
        }
        #expect(r.gpx().components(separatedBy: "<trkpt").count - 1 == r.coordinates.count)
        let err = RoutingError.missingTiles([TileID(name: "E077_N43")!]).summaryJSON.render()
        #expect(err == #"{"error":{"code":"missing_tiles","message":"missing tiles: E077_N43","missing_tiles":["E077_N43"]},"schema_version":1,"status":"error"}"#)
    }
}

struct SplitMix {
    var state: UInt64
    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
    mutating func unit() -> Double { Double(next() >> 11) / Double(1 << 53) }
    mutating func int(_ n: Int) -> Int { Int(next() % UInt64(n)) }
}
