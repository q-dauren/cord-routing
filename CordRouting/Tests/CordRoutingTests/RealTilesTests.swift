import Foundation
import Testing
@testable import CordRouting

/// Hides some tiles of a directory (simulates "not downloaded yet").
struct HidingProvider: TileProvider {
    let inner: DirectoryTileProvider
    let hidden: Set<TileID>
    func source(for tile: TileID) throws -> TileSource? { hidden.contains(tile) ? nil : try inner.source(for: tile) }
    func loadManifest() throws -> Manifest? { try inner.loadManifest() }
}

/// Routes on the real Zailiysky Alatau build (pipeline/build/zailiysky_alatau or $CORD_TILES).
/// Skipped when the tiles are not present.
@Suite("Real tiles: Zailiysky Alatau", .enabled(if: Fixtures.realTiles != nil))
struct RealTilesTests {
    static let router = Router(provider: DirectoryTileProvider(directory: Fixtures.realTiles ?? URL(fileURLWithPath: "/")))

    struct Case: Sendable, CustomTestStringConvertible {
        let name: String
        let from: Coordinate, to: Coordinate
        let km: ClosedRange<Double>
        let minGain: Double
        var testDescription: String { name }
    }

    static let cases: [Case] = [
        Case(name: "Medeu → Shymbulak", from: .init(lon: 77.0590, lat: 43.1575), to: .init(lon: 77.0810, lat: 43.1280),
             km: 4...12, minGain: 400),
        Case(name: "Big Almaty Lake → Shymbulak (over the ridges)", from: .init(lon: 76.9950, lat: 43.0510),
             to: .init(lon: 77.0810, lat: 43.1280), km: 12...40, minGain: 1000),
        Case(name: "Almaty → Tuyuksu (E076 → E077, ~25 km)", from: .init(lon: 76.9500, lat: 43.2400),
             to: .init(lon: 77.0810, lat: 43.0880), km: 20...45, minGain: 1500),
    ]

    @Test("routes are found and plausible", arguments: cases, [RoutingProfile.cordMountain, .hikingMountain])
    func plausible(_ c: Case, _ p: RoutingProfile) async throws {
        let r = try await Self.router.route(RouteRequest(from: c.from, to: c.to, profile: p))
        let chord = Geo.distance(c.from, c.to) / 1000
        let km = r.stats.lengthM / 1000
        #expect(c.km.contains(km), "\(c.name): \(km) km")
        #expect(km >= chord * 0.95 && km <= chord * 3.5, "\(c.name): \(km) km vs chord \(chord) km")
        #expect(r.stats.gainM >= c.minGain, "\(c.name): gain \(r.stats.gainM)")
        #expect(r.stats.durationS > km * 3600 / 6)          // never faster than 6 km/h
        #expect(r.waypoints.allSatisfy { $0.distanceM < 300 })
        // line is continuous: no jump longer than the longest edge segment would allow
        for k in 1..<r.coordinates.count {
            #expect(Geo.distance(r.coordinates[k - 1].coordinate, r.coordinates[k].coordinate) < 5000)
        }
        if p == .cordMountain {
            #expect(!r.segments.contains { $0.sacScale > 4 && $0.sacScale != 255 })   // hard limit T4
        }
    }

    @Test("route across tile borders uses several tiles")
    func crossTile() async throws {
        let r = try await Self.router.route(RouteRequest(from: Self.cases[2].from, to: Self.cases[2].to))
        #expect(r.search.tilesUsed.count >= 2)
    }

    @Test("via point")
    func via() async throws {
        let r = try await Self.router.route(RouteRequest(from: .init(lon: 77.0590, lat: 43.1575),
                                                         to: .init(lon: 77.0590, lat: 43.1575),
                                                         via: [.init(lon: 77.0810, lat: 43.1280)]))
        #expect(r.legs.count == 2)
        #expect(abs(r.stats.gainM - r.stats.lossM) < 50)       // round trip
    }

    @Test("point away from trails reports the distance")
    func tooFar() async {
        do {
            _ = try await Self.router.route(RouteRequest(from: .init(lon: 76.97, lat: 43.15), to: .init(lon: 77.0810, lat: 43.1280)))
            Issue.record("expected error")
        } catch let RoutingError.pointTooFarFromTrail(i, _, d) {
            #expect(i == 0)
            #expect((300...1000).contains(d ?? 0))
        } catch { Issue.record("\(error)") }
    }

    @Test("hidden tile is reported as missing")
    func missing() async {
        let e077 = TileID(name: "E077_N43")!
        let router = Router(provider: HidingProvider(inner: DirectoryTileProvider(directory: Fixtures.realTiles!), hidden: [e077]))
        do {
            _ = try await router.route(RouteRequest(from: Self.cases[2].from, to: Self.cases[2].to))
            Issue.record("expected missing tiles")
        } catch let e as RoutingError {
            #expect(e == .missingTiles([e077]))
        } catch { Issue.record("\(error)") }
    }

    @Test("all real tiles pass full validation")
    func validate() throws {
        let p = DirectoryTileProvider(directory: Fixtures.realTiles!)
        for id in p.availableTiles() {
            let t = try CRDGTile(contentsOf: Fixtures.realTiles!.appendingPathComponent(id.fileName))
            #expect(t.validate().isEmpty, "\(id)")
        }
    }
}
