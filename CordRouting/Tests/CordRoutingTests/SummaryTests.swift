import Foundation
import Testing
@testable import CordRouting

private typealias H = Enums.Highway

private func C(_ lon: Double, _ lat: Double) -> Coordinate { Coordinate(lon: lon, lat: lat) }

/// Points northwards along a meridian, `step` metres apart, with the given elevations.
private func line(_ eles: [Double?], step: Double = 10) -> [RoutePoint] {
    let degPerM = 1 / 111_194.9
    return eles.enumerated().map { RoutePoint(lon: 76.9, lat: 43.1 + Double($0) * step * degPerM, ele: $1) }
}

private func dist(_ a: RoutePoint, _ b: RoutePoint) -> Double {
    Geo.distance(lon1: a.lon, lat1: a.lat, lon2: b.lon, lat2: b.lat)
}

/// Tobler seconds for one segment of length `d` at grade `s`, vmax 6 km/h.
private func tobler(_ d: Double, _ s: Double) -> Double { d / (6 * exp(-3.5 * abs(s + 0.05)) / 3.6) }

/// The previous model: Tobler on the raw Δh/Δd of every segment.
private func rawTobler(_ pts: [RoutePoint]) -> Double {
    zip(pts, pts.dropFirst()).reduce(0) { t, ab in
        let d = dist(ab.0, ab.1)
        let s = (ab.0.ele != nil && ab.1.ele != nil) ? (ab.1.ele! - ab.0.ele!) / d : 0
        return t + tobler(d, s)
    }
}

@Suite("Route summary: travel time and filtered ascent")
struct SummaryTests {
    @Test("Tobler time: flat line equals plain Tobler at −0 grade")
    func flat() {
        let pts = line(Array(repeating: 1000, count: 51))
        let t = RouteBuilder.toblerSeconds(pts, vmaxKmh: 6)
        #expect(abs(t - rawTobler(pts)) < 1e-6)
        #expect(abs(t - tobler(dist(pts[0], pts[50]), 0)) < 0.01)
    }

    @Test("Tobler time: hand evaluation of BRouter calcIncline (shift ±3 m, decay 100 m)")
    func handValues() {
        // 0 → +10 m over d: buf 10 > 3 → shift −3: buf' = 7·e^(−d/100) + 3, s = (10 − buf')/d
        let pts = line([0, 10, 10], step: 100)
        let d1 = dist(pts[0], pts[1]), d2 = dist(pts[1], pts[2])
        let b1 = 7 * exp(-d1 / 100) + 3
        let s1 = (10 - b1) / d1
        // flat segment: buf' > 3 still → shift −3 again; then the remaining buffer keeps "climbing"
        let b2 = (b1 - 3) * exp(-d2 / 100) + 3
        let s2 = (b1 - b2) / d2
        let expected = tobler(d1, s1) + tobler(d2, s2)
        #expect(abs(RouteBuilder.toblerSeconds(pts, vmaxKmh: 6) - expected) < 1e-9)
        // within the ±3 m zone there is no shift: buffer decays towards 0
        let small = line([0, 2], step: 50)
        let d = dist(small[0], small[1])
        let s = (2 - 2 * exp(-d / 100)) / d
        #expect(abs(RouteBuilder.toblerSeconds(small, vmaxKmh: 6) - tobler(d, s)) < 1e-9)
    }

    @Test("Tobler time: DEM noise on a flat trail is smoothed away, raw grades are not")
    func noise() {
        // ±2 m sawtooth every 10 m over 2 km of a flat trail
        let pts = line((0...200).map { 1000 + ($0 % 2 == 0 ? 0 : 2) })
        let flat = tobler(dist(pts[0], pts[200]), 0)
        let smoothed = RouteBuilder.toblerSeconds(pts, vmaxKmh: 6)
        let raw = rawTobler(pts)
        #expect(abs(smoothed / flat - 1) < 0.01)
        #expect(raw / flat > 1.2)
    }

    @Test("Tobler time: a steady long climb gets its true grade")
    func steadyClimb() {
        // 3 km at 12 % in 10 m steps. Once the buffer is saturated (a few hundred metres) every further
        // segment is walked at exactly 12 %; the ≈ g·100 + 3 m still held in the buffer are never charged.
        let pts = line((0...300).map { 1000 + Double($0) * 1.2 })
        let full = RouteBuilder.toblerSeconds(pts, vmaxKmh: 6)
        let firstHalf = RouteBuilder.toblerSeconds(pts[0...150], vmaxKmh: 6)
        let rawSecondHalf = rawTobler(Array(pts[150...]))
        #expect(abs((full - firstHalf) / rawSecondHalf - 1) < 1e-4)
        #expect(full < rawTobler(pts))   // the deferred height makes the start (and the total) a bit faster
    }

    @Test("Tobler time: segments without elevation contribute no height (Δh = 0, like BRouter)")
    func missingElevation() {
        let withGap = line([1000, nil, 1000, 1000])
        let flat = line([1000, 1000, 1000, 1000])
        #expect(abs(RouteBuilder.toblerSeconds(withGap, vmaxKmh: 6) - RouteBuilder.toblerSeconds(flat, vmaxKmh: 6)) < 1e-9)
        // a missing point in the middle of a climb: the 20 m jump across the gap is not seen at all
        let climb = line([1000, nil, 1020])
        #expect(abs(RouteBuilder.toblerSeconds(climb, vmaxKmh: 6) - RouteBuilder.toblerSeconds(flat.prefix(3), vmaxKmh: 6)) < 1e-9)
    }

    @Test("route duration: the elevation buffer restarts at every via point (BRouter routes legs separately)")
    func legsReset() throws {
        var g = SynthGraph()
        // two short, steep edges (≈ 81 m, +20 m each): a lot of buffer is still pending at b
        let a = g.node(76.900, 43.10, ele: 1000), b = g.node(76.901, 43.10, ele: 1020), c = g.node(76.902, 43.10, ele: 1040)
        let p = WayAttributes(highway: H.path, sacScale: 1, hikingRoutes: 8)
        g.edge(a, b, p); g.edge(b, c, p)
        let r = try g.router().routeSync(RouteRequest(from: C(76.900, 43.10), to: C(76.902, 43.10),
                                                      via: [C(76.901, 43.10)], profile: .hikingMountain))
        #expect(r.legs.count == 2)
        let pts = r.coordinates
        let k = r.legs[0].endIndex
        let perLeg = RouteBuilder.toblerSeconds(pts[0...k], vmaxKmh: 6) + RouteBuilder.toblerSeconds(pts[k...], vmaxKmh: 6)
        #expect(abs(r.stats.durationS - perLeg) < 1e-9)
        #expect(abs(r.stats.durationS - RouteBuilder.toblerSeconds(pts, vmaxKmh: 6)) > 1)
        // without the via point it is one leg and one buffer
        let one = try g.router().routeSync(RouteRequest(from: C(76.900, 43.10), to: C(76.902, 43.10), profile: .hikingMountain))
        #expect(abs(one.stats.durationS - RouteBuilder.toblerSeconds(one.coordinates, vmaxKmh: 6)) < 1e-9)
    }

    @Test("cord.ascent_hysteresis_m: default 10, JSON override, validation")
    func ascentParameter() throws {
        #expect(RoutingProfile.hikingMountain.cord.ascentHysteresisM == 10)
        #expect(RoutingProfile.cordMountain.cord.ascentHysteresisM == 10)
        let p = try RoutingProfile.load(json: Data(#"{"cord":{"ascent_hysteresis_m":5}}"#.utf8))
        #expect(p.cord.ascentHysteresisM == 5)
        #expect(throws: RoutingError.self) { try RoutingProfile.load(json: Data(#"{"cord":{"ascent_hysteresis_m":-1}}"#.utf8)) }
        #expect(RouteBuilder.filteredAscent([0, 8, 0, 8], hysteresis: 10) == 8)
        #expect(RouteBuilder.filteredAscent([0, 8, 0, 8], hysteresis: 5) == 11)
    }

    @Test("summary gain/loss use the profile hysteresis; per-edge gain (cost input) keeps the tiles' 5 m")
    func summaryHysteresis() throws {
        var g = SynthGraph()
        let a = g.node(76.900, 43.10, ele: 1000), b = g.node(76.905, 43.10, ele: 1000)
        // 7 m bumps: with 5 m the second bump counts 2 m, with 10 m it does not
        g.edge(a, b, via: [(76.901, 43.10, 1007), (76.902, 43.10, 1000), (76.903, 43.10, 1007), (76.904, 43.10, 1000)],
               WayAttributes(highway: H.path, sacScale: 1, hikingRoutes: 8))
        func run(_ p: RoutingProfile) throws -> Route {
            try g.router().routeSync(RouteRequest(from: C(76.900, 43.10), to: C(76.905, 43.10), profile: p))
        }
        let r10 = try run(.hikingMountain)
        #expect(abs(r10.stats.gainM - 7) < 1e-9 && abs(r10.stats.lossM - 7) < 1e-9)
        #expect(abs(r10.stats.gainEdgeSumM - 9) < 1e-6)
        var p5 = RoutingProfile.hikingMountain
        p5.cord.ascentHysteresisM = 5
        let r5 = try run(p5)
        #expect(abs(r5.stats.gainM - 9) < 1e-9 && abs(r5.stats.lossM - 9) < 1e-9)
        // summary only: cost and path are identical
        #expect(r5.stats.cost == r10.stats.cost && r5.coordinates == r10.coordinates)
    }
}
