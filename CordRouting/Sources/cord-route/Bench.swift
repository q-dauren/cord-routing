import Foundation
import CordRouting

/// Deterministic PRNG (SplitMix64) so `--seed` reproduces the same pairs.
struct SplitMix64: RandomNumberGenerator {
    var state: UInt64
    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
}

enum BenchCommand {
    struct Pair { var from: Coordinate; var to: Coordinate }

    static func run(_ args: Args) async throws -> Int32 {
        let dir = try CLI.tilesDir(args)
        let profile = try CLI.loadProfile(args)
        let runs = max(1, try args.int("runs", 3))
        let pairs: [Pair]
        if let file = args.one("pairs") {
            pairs = try String(contentsOfFile: file, encoding: .utf8).split(whereSeparator: \.isNewline).compactMap { line in
                let t = line.trimmingCharacters(in: .whitespaces)
                if t.isEmpty || t.hasPrefix("#") { return nil }
                let v = t.split(separator: ",").compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
                guard v.count == 4 else { throw UsageError(description: "pairs file: expected lon1,lat1,lon2,lat2: \(t)") }
                return Pair(from: Coordinate(lon: v[0], lat: v[1]), to: Coordinate(lon: v[2], lat: v[3]))
            }
        } else if args.one("random") != nil {
            pairs = try randomPairs(dir: dir, args: args, profile: profile)
        } else {
            throw UsageError(description: "bench: give --pairs FILE or --random N")
        }

        var cold: [Double] = [], warm: [Double] = [], settled: [Int] = [], km: [Double] = []
        var failures: [String: Int] = [:]
        let verbose = args.has("verbose")
        for (i, p) in pairs.enumerated() {
            // cold: fresh router → tiles mapped and cost tables built inside the timing
            let coldRouter = Router(provider: DirectoryTileProvider(directory: dir))
            let req = RouteRequest(from: p.from, to: p.to, profile: profile)
            let t0 = DispatchTime.now().uptimeNanoseconds
            do {
                let r = try await coldRouter.route(req)
                cold.append(Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e6)
                var best = Double.infinity
                for _ in 0..<runs {
                    let t1 = DispatchTime.now().uptimeNanoseconds
                    _ = try await coldRouter.route(req)
                    best = min(best, Double(DispatchTime.now().uptimeNanoseconds - t1) / 1e6)
                }
                warm.append(best)
                settled.append(r.search.settledNodes)
                km.append(r.stats.lengthM / 1000)
                if verbose {
                    print(String(format: "%3d %@ → %@  %6.2f km  ↑%5.0f m  %7d settled  cold %7.1f ms  warm %7.1f ms",
                                 i, p.from.description, p.to.description, r.stats.lengthM / 1000, r.stats.gainM,
                                 r.search.settledNodes, cold.last!, best))
                }
            } catch let e as RoutingError {
                failures[e.code, default: 0] += 1
                if verbose { print(String(format: "%3d %@ → %@  FAILED %@", i, p.from.description, p.to.description, e.description)) }
            }
        }
        func pct(_ a: [Double], _ q: Double) -> Double {
            guard !a.isEmpty else { return .nan }
            let s = a.sorted()
            return s[min(s.count - 1, Int((Double(s.count - 1) * q).rounded()))]
        }
        let summary: JSONValue = .object([
            "profile": .string(profile.name),
            "pairs": .int(pairs.count),
            "ok": .int(warm.count),
            "failures": .object(failures.mapValues { .int($0) }),
            "route_km": .object(["median": .num(pct(km, 0.5), 2), "max": .num(km.max() ?? .nan, 2)]),
            "settled_nodes": .object(["median": .num(pct(settled.map(Double.init), 0.5), 0),
                                      "max": .int(settled.max() ?? 0)]),
            "warm_ms": .object(["median": .num(pct(warm, 0.5), 1), "p95": .num(pct(warm, 0.95), 1),
                                "max": .num(warm.max() ?? .nan, 1)]),
            "cold_ms": .object(["median": .num(pct(cold, 0.5), 1), "p95": .num(pct(cold, 0.95), 1),
                                "max": .num(cold.max() ?? .nan, 1)]),
        ])
        print(summary.render(pretty: !args.has("json")))
        return 0
    }

    /// Random node pairs whose straight-line distance is within [min-km, max-km], optionally inside a bbox.
    static func randomPairs(dir: URL, args: Args, profile: RoutingProfile) throws -> [Pair] {
        let n = try args.int("random", 20)
        var rng = SplitMix64(state: UInt64(try args.int("seed", 1)))
        let minKm = try args.double("min-km", 15), maxKm = try args.double("max-km", 30)
        var bbox: [Double]?
        if let b = args.one("bbox") {
            let v = b.split(separator: ",").compactMap { Double($0) }
            guard v.count == 4 else { throw UsageError(description: "--bbox expects minLon,minLat,maxLon,maxLat") }
            bbox = v
        }
        let provider = DirectoryTileProvider(directory: dir)
        var nodes: [Coordinate] = []
        for id in provider.availableTiles() {
            let t = try CRDGTile(contentsOf: dir.appendingPathComponent(id.fileName))
            for i in 0..<t.nodeCount where t.adjStart(i + 1) > t.adjStart(i) {
                let c = t.nodeCoordinate(i)
                if let b = bbox, !(c.lon >= b[0] && c.lat >= b[1] && c.lon <= b[2] && c.lat <= b[3]) { continue }
                nodes.append(c)
            }
        }
        guard nodes.count >= 2 else { throw UsageError(description: "bench: no graph nodes in the selected area") }
        func dist(_ a: Coordinate, _ b: Coordinate) -> Double {
            let r = 6_371_008.8, d = Double.pi / 180
            let s1 = sin((b.lat - a.lat) * d / 2), s2 = sin((b.lon - a.lon) * d / 2)
            return 2 * r * asin(min(1, (s1 * s1 + cos(a.lat * d) * cos(b.lat * d) * s2 * s2).squareRoot()))
        }
        var out: [Pair] = []
        var attempts = 0
        while out.count < n && attempts < n * 20000 {
            attempts += 1
            let a = nodes[Int.random(in: 0..<nodes.count, using: &rng)]
            let b = nodes[Int.random(in: 0..<nodes.count, using: &rng)]
            let d = dist(a, b) / 1000
            if d >= minKm && d <= maxKm { out.append(Pair(from: a, to: b)) }
        }
        return out
    }
}
