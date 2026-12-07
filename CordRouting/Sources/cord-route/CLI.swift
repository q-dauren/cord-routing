import Foundation
import CordRouting

/// Exit codes (stable, used by the stage-3 comparison scripts).
enum ExitCode: Int32 {
    case ok = 0, failure = 1, noRoute = 2, pointTooFar = 3, missingTiles = 4, usage = 64
}

struct UsageError: Error, CustomStringConvertible { let description: String }

/// `--key value` / `--flag` parser; repeated keys keep all values.
struct Args {
    var values: [String: [String]] = [:]
    var flags: Set<String> = []
    var positional: [String] = []
    static let flagNames: Set<String> = ["json", "pretty", "segments", "quiet", "help", "verbose", "validate"]

    init(_ argv: [String]) throws {
        var i = 0
        while i < argv.count {
            let a = argv[i]
            if a.hasPrefix("--") {
                var k = String(a.dropFirst(2))
                if let eq = k.firstIndex(of: "=") {
                    values[String(k[..<eq]), default: []].append(String(k[k.index(after: eq)...]))
                } else if Self.flagNames.contains(k) {
                    flags.insert(k)
                } else {
                    guard i + 1 < argv.count else { throw UsageError(description: "missing value for --\(k)") }
                    i += 1
                    values[k, default: []].append(argv[i])
                    k = ""
                }
            } else {
                positional.append(a)
            }
            i += 1
        }
    }

    func one(_ k: String) -> String? { values[k]?.last }
    func all(_ k: String) -> [String] { values[k] ?? [] }
    func required(_ k: String) throws -> String {
        guard let v = one(k) else { throw UsageError(description: "--\(k) is required") }
        return v
    }
    func double(_ k: String, _ def: Double) throws -> Double {
        guard let s = one(k) else { return def }
        guard let v = Double(s) else { throw UsageError(description: "--\(k): not a number: \(s)") }
        return v
    }
    func int(_ k: String, _ def: Int) throws -> Int {
        guard let s = one(k) else { return def }
        guard let v = Int(s) else { throw UsageError(description: "--\(k): not an integer: \(s)") }
        return v
    }
    func has(_ f: String) -> Bool { flags.contains(f) }
}

func parseCoordinate(_ s: String) throws -> Coordinate {
    let p = s.split(separator: ",").map { Double($0.trimmingCharacters(in: .whitespaces)) }
    guard p.count == 2, let lon = p[0], let lat = p[1] else {
        throw UsageError(description: "bad coordinate '\(s)', expected lon,lat (e.g. 77.0570,43.1570)")
    }
    return Coordinate(lon: lon, lat: lat)
}

func stderrPrint(_ s: String) {
    FileHandle.standardError.write((s + "\n").data(using: .utf8)!)
}

enum CLI {
    static let usage = """
    cord-route — offline hiking router over CRDG tiles (CordRouting)

    USAGE
      cord-route route   --tiles DIR --from LON,LAT --to LON,LAT [--via LON,LAT]...
                         [--profile NAME|FILE.json] [--set KEY=VALUE]... [--snap-radius M]
                         [--format geojson|gpx] [--out FILE] [--json [--segments]] [--pretty]
      cord-route bench   --tiles DIR [--profile ...] [--set ...]
                         (--pairs FILE.csv | --random N [--seed S] [--min-km 15] [--max-km 30]
                          [--bbox MINLON,MINLAT,MAXLON,MAXLAT]) [--runs 3] [--json] [--verbose]
      cord-route info    --tiles DIR [--validate]
      cord-route profile --dump NAME | --check FILE.json [--set KEY=VALUE]...

    Coordinates are lon,lat (like GeoJSON and BRouter's lonlats).
    Built-in profiles: hiking-mountain (exact port of hiking-mountain.brf), cord-mountain (app default).
    --set overrides one profile key, e.g. --set consider_elevation=1 --set cord.max_sac_scale=3

    EXIT CODES
      0 ok, 1 other error, 2 no route, 3 waypoint too far from a trail, 4 missing tiles, 64 usage
    """

    static func run(_ argv: [String]) async -> Int32 {
        guard let cmd = argv.first, cmd != "--help", cmd != "-h", cmd != "help" else {
            print(usage)
            return argv.isEmpty ? ExitCode.usage.rawValue : 0
        }
        var wantsJSON = argv.contains("--json")
        do {
            let args = try Args(Array(argv.dropFirst()))
            wantsJSON = args.has("json")
            switch cmd {
            case "route": return try await RouteCommand.run(args)
            case "bench": return try await BenchCommand.run(args)
            case "info": return try InfoCommand.run(args)
            case "profile": return try ProfileCommand.run(args)
            default: throw UsageError(description: "unknown command \(cmd)")
            }
        } catch let e as UsageError {
            stderrPrint("error: \(e.description)\n\n\(usage)")
            return ExitCode.usage.rawValue
        } catch let e as RoutingError {
            if wantsJSON { print(e.summaryJSON.render()) } else { stderrPrint("error: \(e.description)") }
            return exitCode(for: e).rawValue
        } catch {
            stderrPrint("error: \(error)")
            return ExitCode.failure.rawValue
        }
    }

    static func exitCode(for e: RoutingError) -> ExitCode {
        switch e {
        case .noRoute: .noRoute
        case .pointTooFarFromTrail: .pointTooFar
        case .missingTiles: .missingTiles
        default: .failure
        }
    }

    /// Profile from `--profile` (built-in name or JSON file; default cord-mountain) plus `--set` overrides.
    static func loadProfile(_ args: Args) throws -> RoutingProfile {
        let spec = args.one("profile") ?? "cord-mountain"
        var profile: RoutingProfile
        if let b = RoutingProfile.builtin(spec) {
            profile = b
        } else {
            let url = URL(fileURLWithPath: spec)
            guard FileManager.default.fileExists(atPath: url.path) else {
                throw UsageError(description: "--profile: no built-in profile or file named \(spec)")
            }
            profile = try RoutingProfile.load(json: Data(contentsOf: url))
        }
        let sets = args.all("set")
        if sets.isEmpty { return profile }
        var obj = try JSONSerialization.jsonObject(with: profile.jsonData()) as! [String: Any]
        for s in sets {
            guard let eq = s.firstIndex(of: "=") else { throw UsageError(description: "--set expects KEY=VALUE, got \(s)") }
            let key = String(s[..<eq]), raw = String(s[s.index(after: eq)...])
            let value: Any = (try? JSONSerialization.jsonObject(with: Data(raw.utf8), options: [.fragmentsAllowed])) ?? raw
            let path = key.split(separator: ".").map(String.init)
            if path.count == 1 {
                guard obj[key] != nil else { throw UsageError(description: "--set: unknown profile key \(key)") }
                obj[key] = value
            } else if path.count == 2, var sub = obj[path[0]] as? [String: Any] {
                guard sub[path[1]] != nil else { throw UsageError(description: "--set: unknown profile key \(key)") }
                sub[path[1]] = value
                obj[path[0]] = sub
            } else {
                throw UsageError(description: "--set: unknown profile key \(key)")
            }
        }
        return try RoutingProfile.load(json: JSONSerialization.data(withJSONObject: obj))
    }

    static func tilesDir(_ args: Args) throws -> URL {
        let d = URL(fileURLWithPath: try args.required("tiles"))
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: d.path, isDirectory: &isDir), isDir.boolValue else {
            throw UsageError(description: "--tiles: not a directory: \(d.path)")
        }
        return d
    }
}

enum RouteCommand {
    static func run(_ args: Args) async throws -> Int32 {
        let dir = try CLI.tilesDir(args)
        let from = try parseCoordinate(try args.required("from"))
        let to = try parseCoordinate(try args.required("to"))
        let via = try args.all("via").map(parseCoordinate)
        let profile = try CLI.loadProfile(args)
        let radius = try args.double("snap-radius", 300)
        let router = Router(provider: DirectoryTileProvider(directory: dir))
        let json = args.has("json")
        let route: Route
        do {
            route = try await router.route(RouteRequest(from: from, to: to, via: via, profile: profile, snapRadius: radius))
        } catch let e as RoutingError {
            if json { print(e.summaryJSON.render(pretty: args.has("pretty"))) } else { stderrPrint("error: \(e.description)") }
            return CLI.exitCode(for: e).rawValue
        }
        if let out = args.one("out") {
            let format = args.one("format") ?? (out.lowercased().hasSuffix(".gpx") ? "gpx" : "geojson")
            let text: String
            switch format {
            case "geojson": text = route.geoJSON(pretty: args.has("pretty"))
            case "gpx": text = route.gpx()
            default: throw UsageError(description: "--format must be geojson or gpx")
            }
            try text.write(to: URL(fileURLWithPath: out), atomically: true, encoding: .utf8)
        } else if let format = args.one("format") {
            // no --out: write the track to stdout (summary goes to stderr)
            print(format == "gpx" ? route.gpx() : route.geoJSON(pretty: args.has("pretty")), terminator: "")
            if !args.has("quiet") { stderrPrint(humanSummary(route)) }
            return 0
        }
        if json {
            print(route.summaryJSON(includeSegments: args.has("segments")).render(pretty: args.has("pretty")))
        } else if !args.has("quiet") {
            print(humanSummary(route))
        }
        return 0
    }

    static func humanSummary(_ r: Route) -> String {
        let s = r.stats
        let h = Int(s.durationS) / 3600, m = (Int(s.durationS) % 3600) / 60
        var lines = [
            "profile   \(r.profileName)",
            String(format: "length    %.2f km", s.lengthM / 1000),
            String(format: "ascent    %.0f m   descent %.0f m   (edge sums %.0f / %.0f m)", s.gainM, s.lossM, s.gainEdgeSumM, s.lossEdgeSumM),
            String(format: "elevation %.0f … %.0f m", s.minElevationM ?? .nan, s.maxElevationM ?? .nan),
            "time      \(h) h \(String(format: "%02d", m)) min (Tobler)",
            String(format: "cost      %.0f", s.cost),
            "points    \(r.coordinates.count), segments \(r.segments.count)",
            String(format: "search    %d nodes settled, %.1f ms, tiles %@", r.search.settledNodes, r.search.elapsedMs,
                   r.search.tilesUsed.map(\.name).joined(separator: ",")),
        ]
        for (i, w) in r.waypoints.enumerated() {
            lines.append(String(format: "waypoint  %d snapped %.0f m → %@", i, w.distanceM, w.snapped.description))
        }
        for w in r.warnings {
            lines.append(String(format: "warning   %@ %@ [%d–%d] %.0f m", w.kind.rawValue, w.detail ?? "", w.startIndex, w.endIndex, w.lengthM))
        }
        return lines.joined(separator: "\n")
    }
}

enum InfoCommand {
    static func run(_ args: Args) throws -> Int32 {
        let dir = try CLI.tilesDir(args)
        let provider = DirectoryTileProvider(directory: dir)
        let manifest = try provider.loadManifest()
        if let m = manifest {
            print("manifest: region \(m.region.name), format \(m.format) \(m.formatVersion), dataset \(m.datasetID), \(m.tiles.count) tiles")
        } else {
            print("manifest: none")
        }
        var bad = 0
        for id in provider.availableTiles() {
            let t = try CRDGTile(contentsOf: dir.appendingPathComponent(id.fileName))
            let h = t.header
            var notes: [String] = []
            if args.has("validate") { notes += t.validate() }
            if let m = manifest {
                if let mt = m.tile(id) {
                    if mt.size != t.byteCount { notes.append("size \(t.byteCount) != manifest \(mt.size)") }
                    if mt.nodes != t.nodeCount || mt.edges != t.edgeCount { notes.append("node/edge counts differ from manifest") }
                } else {
                    notes.append("not in manifest")
                }
                if m.datasetIDValue != h.datasetID { notes.append("dataset_id \(h.datasetIDString) != manifest") }
            }
            bad += notes.isEmpty ? 0 : 1
            print(String(format: "%@ v%d.%d dataset %@ nodes %7d edges %7d attrs %4d grid %dx%d %9d bytes %@",
                         id.name, h.versionMajor, h.versionMinor, h.datasetIDString, t.nodeCount, t.edgeCount,
                         t.attrCount, h.gridCols, h.gridRows, t.byteCount,
                         notes.isEmpty ? (args.has("validate") ? "OK" : "") : "PROBLEMS: " + notes.joined(separator: "; ")))
        }
        return bad == 0 ? 0 : ExitCode.failure.rawValue
    }
}

enum ProfileCommand {
    static func run(_ args: Args) throws -> Int32 {
        if let name = args.one("dump") {
            var a = args
            a.values["profile"] = [name]
            let p = try CLI.loadProfile(a)
            print(String(decoding: try p.jsonData(), as: UTF8.self))
            return 0
        }
        if let file = args.one("check") {
            var a = args
            a.values["profile"] = [file]
            let p = try CLI.loadProfile(a)
            print("OK: \(p.name)")
            return 0
        }
        throw UsageError(description: "profile: use --dump NAME or --check FILE")
    }
}
