import Foundation
import Testing
@testable import CordRouting

@Suite("Profile")
struct ProfileTests {
    typealias H = Enums.Highway

    func cf(_ a: WayAttributes, _ p: RoutingProfile = .hikingMountain) -> WayCostFactors { p.costFactors(for: a) }

    @Test("costfactors match hand evaluation of hiking-mountain.brf")
    func brouterValues() {
        // path, T2, no surface, not a hiking route: SAC 2 vs preferred 1 → K2 = 0.6; raw 1.6 × 1.2 (non-route)
        var a = WayAttributes(highway: H.path, sacScale: 2)
        #expect(abs(cf(a).costfactor - 1.92) < 1e-9)
        a.hikingRoutes = 4   // rwn: no non-route multiplier
        #expect(abs(cf(a).costfactor - 1.6) < 1e-9)
        // path T3: (1.6^2 − 1) = 1.56 → raw 2.56 × 1.2
        #expect(abs(cf(WayAttributes(highway: H.path, sacScale: 3)).costfactor - 3.072) < 1e-9)
        // untagged path: SAC 0 vs preferred 1 → K1 = 0.05
        #expect(abs(cf(WayAttributes(highway: H.path)).costfactor - 1.05 * 1.2) < 1e-9)
        // track grade1 asphalt: 1 + 0.1 (grade1) + 0.05 (SAC) = 1.15 × 1.2; up −0.1, down +0.2
        let tr = cf(WayAttributes(highway: H.track, surface: Enums.Surface.asphalt, tracktype: 1))
        #expect(abs(tr.costfactor - 1.38) < 1e-9)
        #expect(abs(tr.uphill - 1.28) < 1e-9 && abs(tr.downhill - 1.58) < 1e-9)
        // gravel track: surface penalty 0.2
        #expect(abs(cf(WayAttributes(highway: H.track, surface: Enums.Surface.gravel)).costfactor - 1.25 * 1.2) < 1e-9)
        // residential 1.1, primary 10, unclassified 1.5, steps 3.0 (consider_elevation false) — all × 1.2
        #expect(abs(cf(WayAttributes(highway: H.residential)).costfactor - 1.32) < 1e-9)
        #expect(abs(cf(WayAttributes(highway: H.primary)).costfactor - 12) < 1e-9)
        #expect(abs(cf(WayAttributes(highway: H.unclassified)).costfactor - 1.8) < 1e-9)
        #expect(abs(cf(WayAttributes(highway: H.steps)).costfactor - 3.6) < 1e-9)
        // via_ferrata is an unknown highway: cost_of_unknown 2 × 1.2
        #expect(abs(cf(WayAttributes(highway: H.viaFerrata)).costfactor - 2.4) < 1e-9)
    }

    @Test("SAC above SAC_scale_limit: 9000 penalty; BRouter quirk makes it forbidden off hiking routes")
    func sacLimit() {
        let off = cf(WayAttributes(highway: H.path, sacScale: 4))
        #expect(off.aboveSacLimit && off.forbidden)               // (1 + 9000) × 1.2 > 10000
        let on = cf(WayAttributes(highway: H.path, sacScale: 4, hikingRoutes: 8))
        #expect(on.aboveSacLimit && !on.forbidden && abs(on.costfactor - 9001) < 1e-9)
    }

    @Test("access: private + foot=yes is allowed; access=no without foot is 100000")
    func access() {
        #expect(cf(WayAttributes(highway: H.track, foot: 1, access: 6)).accessPenalty == 0)
        let no = cf(WayAttributes(highway: H.track, access: 7))
        #expect(no.accessPenalty == 100000 && no.forbidden)
    }

    @Test("Cord extensions: hard SAC limit, via ferrata, trail visibility")
    func cordExtensions() {
        let p = RoutingProfile.cordMountain
        #expect(cf(WayAttributes(highway: H.path, sacScale: 5, hikingRoutes: 8), p).forbidden)
        #expect(!cf(WayAttributes(highway: H.path, sacScale: 4, hikingRoutes: 8), p).forbidden)
        #expect(cf(WayAttributes(highway: H.viaFerrata), p).forbidden)
        let vis = cf(WayAttributes(highway: H.path, sacScale: 2, trailVisibility: 5, hikingRoutes: 8), p).costfactor
        #expect(abs(vis - 2.0) < 1e-9)   // T2 preferred → 1.0, + horrible 1.0
    }

    @Test("JSON: round trip, partial override, BRouter-style 0/1 booleans")
    func json() throws {
        let p = RoutingProfile.cordMountain
        let back = try RoutingProfile.load(json: p.jsonData())
        #expect(back == p)
        let partial = try RoutingProfile.load(json: Data(#"{"name":"t","SAC_scale_limit":4,"consider_elevation":1,"cord":{"max_sac_scale":5.0}}"#.utf8))
        var expected = RoutingProfile.hikingMountain
        expected.name = "t"; expected.sacScaleLimit = 4; expected.considerElevation = true; expected.cord.maxSacScale = 5
        #expect(partial == expected)
        #expect(throws: RoutingError.self) { try RoutingProfile.load(json: Data(#"{"uphillcostvalue":-1}"#.utf8)) }
        #expect(throws: RoutingError.self) { try RoutingProfile.load(json: Data(#"{"cord":{"ford_way_cost":-5}}"#.utf8)) }
        #expect(throws: RoutingError.self) { try RoutingProfile.load(json: Data(#"{"SAC_scale_limit":"x"}"#.utf8)) }
    }

    @Test("elevation cost model: steady climb charged above cutoff, weights ≤ 1")
    func elevation() {
        let m = CostModel(profile: .cordMountain)
        let e = CostEntry(forbidden: false, cf: 1.2, cfUp: 1.5, cfDown: 1.3, blockForward: false, blockBackward: false,
                          hikingRoute: true, fixed: 0)
        // 100 m at 20 %: up excess = 20 − 3 = 17 m → 17 × 7 = 119; upW = 1 → 100 × 1.5
        #expect(abs(m.edgeCost(e, length: 100, gain: 20, loss: 0, maxUp: 200, maxDown: 0) - 269) < 1e-9)
        // flat: plain costfactor
        #expect(abs(m.edgeCost(e, length: 100, gain: 0, loss: 0, maxUp: 0, maxDown: 0) - 120) < 1e-9)
        // below cutoff: free
        #expect(abs(m.edgeCost(e, length: 100, gain: 2, loss: 0, maxUp: 20, maxDown: 0) - 120) < 1e-9)
        // hiking-mountain (consider_elevation false): no height cost, cutoff 1.5 %, but uphill costfactor applies
        let h = CostModel(profile: .hikingMountain)
        #expect(abs(h.edgeCost(e, length: 100, gain: 20, loss: 0, maxUp: 200, maxDown: 0) - 150) < 1e-9)
        // every cost is ≥ length (heuristic admissibility)
        for g in stride(from: 0.0, through: 80, by: 7) {
            for l in stride(from: 0.0, through: 80, by: 9) {
                #expect(m.edgeCost(e, length: 100, gain: g, loss: l, maxUp: 900, maxDown: 900) >= 100)
            }
        }
    }

    @Test("filtered ascent ignores noise below the hysteresis")
    func filteredAscent() {
        #expect(RouteBuilder.filteredAscent([0, 3, 0, 3, 0, 3], hysteresis: 5) == 3)
        #expect(RouteBuilder.filteredAscent([0, 10, 0, 10], hysteresis: 5) == 15)
        #expect(RouteBuilder.filteredAscent([100, 50], hysteresis: 5) == 0)
    }
}
