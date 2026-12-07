import Foundation

/// Minimal JSON value with deterministic rendering: object keys sorted, numbers with a fixed number
/// of decimals (trailing zeros trimmed). Used for the CLI's machine-readable output and GeoJSON.
public indirect enum JSONValue: Sendable, Hashable {
    case null
    case bool(Bool)
    case int(Int)
    /// number rounded to `digits` decimals
    case number(Double, digits: Int)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])

    public static func num(_ v: Double, _ digits: Int = 1) -> JSONValue { .number(v, digits: digits) }
    public static func opt(_ v: Double?, _ digits: Int = 1) -> JSONValue { v.map { .number($0, digits: digits) } ?? .null }
    public static func opt(_ v: String?) -> JSONValue { v.map(JSONValue.string) ?? .null }

    public func render(pretty: Bool = false) -> String {
        var out = ""
        write(&out, pretty: pretty, indent: 0)
        return out
    }

    private func write(_ o: inout String, pretty: Bool, indent: Int) {
        let nl = pretty ? "\n" : ""
        func pad(_ n: Int) -> String { pretty ? String(repeating: "  ", count: n) : "" }
        switch self {
        case .null: o += "null"
        case .bool(let b): o += b ? "true" : "false"
        case .int(let i): o += String(i)
        case let .number(v, d):
            guard v.isFinite else { o += "null"; return }
            var s = String(format: "%.\(d)f", v)
            if s.contains(".") {
                while s.hasSuffix("0") { s.removeLast() }
                if s.hasSuffix(".") { s.removeLast() }
            }
            if s == "-0" { s = "0" }
            o += s
        case .string(let s): o += Self.quote(s)
        case .array(let a):
            if a.isEmpty { o += "[]"; return }
            // keep coordinate arrays (all numbers) on one line
            let flat = !pretty || a.allSatisfy { if case .number = $0 { true } else if case .int = $0 { true } else { false } }
            o += "["
            for (i, v) in a.enumerated() {
                if i > 0 { o += flat && pretty ? ", " : "," }
                if !flat { o += nl + pad(indent + 1) }
                v.write(&o, pretty: pretty, indent: indent + 1)
            }
            if !flat { o += nl + pad(indent) }
            o += "]"
        case .object(let d):
            if d.isEmpty { o += "{}"; return }
            o += "{"
            for (i, k) in d.keys.sorted().enumerated() {
                if i > 0 { o += "," }
                o += nl + pad(indent + 1) + Self.quote(k) + (pretty ? ": " : ":")
                d[k]!.write(&o, pretty: pretty, indent: indent + 1)
            }
            o += nl + pad(indent) + "}"
        }
    }

    static func quote(_ s: String) -> String {
        var r = "\""
        for u in s.unicodeScalars {
            switch u {
            case "\"": r += "\\\""
            case "\\": r += "\\\\"
            case "\n": r += "\\n"
            case "\r": r += "\\r"
            case "\t": r += "\\t"
            case _ where u.value < 0x20: r += String(format: "\\u%04x", u.value)
            default: r.unicodeScalars.append(u)
            }
        }
        return r + "\""
    }
}

/// Output schema version of `Route.summaryJSON` and the CLI's `--json` output. Bump on breaking changes.
public let routeSummarySchemaVersion = 1

extension Route {
    static func pos(_ c: Coordinate) -> JSONValue { .array([.num(c.lon, 7), .num(c.lat, 7)]) }

    func warningJSON(_ w: RouteWarning) -> JSONValue {
        .object(["kind": .string(w.kind.rawValue), "start_index": .int(w.startIndex), "end_index": .int(w.endIndex),
                 "length_m": .num(w.lengthM), "detail": .opt(w.detail)])
    }

    func segmentJSON(_ s: RouteSegment) -> [String: JSONValue] {
        ["start_index": .int(s.startIndex), "end_index": .int(s.endIndex), "length_m": .num(s.lengthM),
         "gain_m": .num(s.gainM), "loss_m": .num(s.lossM), "avg_grade_percent": .num(s.avgGradePercent),
         "max_up_permille": .int(s.maxUpPermille), "max_down_permille": .int(s.maxDownPermille),
         "grade_class": .int(s.gradeClass), "highway": .opt(s.highway), "sac_scale": .int(s.sacScale),
         "trail_visibility": .opt(s.trailVisibility), "surface": .opt(s.surface), "tracktype": .opt(s.tracktype),
         "hiking_route": .bool(s.hikingRoute), "flags": .array(s.flags.map(JSONValue.string))]
    }

    /// Machine-readable summary (stable keys and rounding). Documented in README.md.
    public func summaryJSON(includeSegments: Bool = false) -> JSONValue {
        var d: [String: JSONValue] = [
            "schema_version": .int(routeSummarySchemaVersion),
            "status": .string("ok"),
            "profile": .string(profileName),
            "length_m": .num(stats.lengthM),
            "gain_m": .num(stats.gainM),
            "loss_m": .num(stats.lossM),
            "gain_edge_sum_m": .num(stats.gainEdgeSumM),
            "loss_edge_sum_m": .num(stats.lossEdgeSumM),
            "duration_s": .num(stats.durationS, 0),
            "cost": .num(stats.cost, 0),
            "min_ele_m": .opt(stats.minElevationM),
            "max_ele_m": .opt(stats.maxElevationM),
            "point_count": .int(coordinates.count),
            "segment_count": .int(segments.count),
            "waypoints": .array(waypoints.map {
                .object(["input": Self.pos($0.input), "snapped": Self.pos($0.snapped),
                         "distance_m": .num($0.distanceM), "tile": .string($0.tile.name)])
            }),
            "legs": .array(legs.map {
                .object(["start_index": .int($0.startIndex), "end_index": .int($0.endIndex), "length_m": .num($0.lengthM),
                         "cost": .num($0.cost, 0), "settled_nodes": .int($0.settledNodes)])
            }),
            "warnings": .array(warnings.map(warningJSON)),
            "features": .array(features.map {
                .object(["kind": .string($0.kind.rawValue), "index": .int($0.index), "detail": .opt($0.detail)])
            }),
            "missing_tiles": .array(missingTiles.map { .string($0.name) }),
            "search": .object(["settled_nodes": .int(search.settledNodes), "elapsed_ms": .num(search.elapsedMs, 1),
                               "tiles_used": .array(search.tilesUsed.map { .string($0.name) })]),
        ]
        if includeSegments { d["segments"] = .array(segments.map { .object(segmentJSON($0)) }) }
        return .object(d)
    }

    func line(_ from: Int, _ to: Int) -> JSONValue {
        .array(coordinates[from...to].map { p in
            p.ele.map { .array([.num(p.lon, 7), .num(p.lat, 7), .num($0, 1)]) } ?? .array([.num(p.lon, 7), .num(p.lat, 7)])
        })
    }

    /// GeoJSON FeatureCollection: the route line (3D coordinates, summary in properties), one LineString
    /// per segment (attributes for colouring), one Point per waypoint.
    public func geoJSON(pretty: Bool = false) -> String {
        var feats: [JSONValue] = []
        let last = coordinates.count - 1
        feats.append(.object([
            "type": .string("Feature"),
            "geometry": .object(["type": .string("LineString"), "coordinates": line(0, last)]),
            "properties": .object([
                "kind": .string("route"), "profile": .string(profileName), "length_m": .num(stats.lengthM),
                "gain_m": .num(stats.gainM), "loss_m": .num(stats.lossM), "duration_s": .num(stats.durationS, 0),
                "cost": .num(stats.cost, 0), "warnings": .array(warnings.map(warningJSON)),
            ]),
        ]))
        for (i, s) in segments.enumerated() {
            var props = segmentJSON(s)
            props["kind"] = .string("segment")
            props["segment"] = .int(i)
            feats.append(.object([
                "type": .string("Feature"),
                "geometry": .object(["type": .string("LineString"), "coordinates": line(s.startIndex, s.endIndex)]),
                "properties": .object(props),
            ]))
        }
        for (i, w) in waypoints.enumerated() {
            feats.append(.object([
                "type": .string("Feature"),
                "geometry": .object(["type": .string("Point"), "coordinates": Self.pos(w.snapped)]),
                "properties": .object(["kind": .string("waypoint"), "index": .int(i), "snap_distance_m": .num(w.distanceM)]),
            ]))
        }
        return JSONValue.object(["type": .string("FeatureCollection"), "features": .array(feats)]).render(pretty: pretty) + "\n"
    }

    /// GPX 1.1 track with elevations, waypoints as `<wpt>`.
    public func gpx(name: String = "Cord route") -> String {
        func esc(_ s: String) -> String {
            s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
                .replacingOccurrences(of: ">", with: "&gt;").replacingOccurrences(of: "\"", with: "&quot;")
        }
        func f(_ v: Double, _ d: Int) -> String { String(format: "%.\(d)f", v) }
        var s = """
        <?xml version="1.0" encoding="UTF-8"?>
        <gpx version="1.1" creator="cord-route" xmlns="http://www.topografix.com/GPX/1/1">
          <metadata><name>\(esc(name))</name></metadata>

        """
        for (i, w) in waypoints.enumerated() {
            s += "  <wpt lat=\"\(f(w.snapped.lat, 7))\" lon=\"\(f(w.snapped.lon, 7))\"><name>\(i)</name></wpt>\n"
        }
        s += "  <trk>\n    <name>\(esc(name))</name>\n    <trkseg>\n"
        for p in coordinates {
            s += "      <trkpt lat=\"\(f(p.lat, 7))\" lon=\"\(f(p.lon, 7))\">"
            if let e = p.ele { s += "<ele>\(f(e, 1))</ele>" }
            s += "</trkpt>\n"
        }
        s += "    </trkseg>\n  </trk>\n</gpx>\n"
        return s
    }
}

extension RoutingError {
    /// Machine-readable error object for the CLI (`status: "error"`).
    public var summaryJSON: JSONValue {
        var e: [String: JSONValue] = ["code": .string(code), "message": .string(description)]
        switch self {
        case .noRoute(let leg): e["leg"] = .int(leg)
        case let .pointTooFarFromTrail(i, r, d):
            e["waypoint_index"] = .int(i); e["snap_radius_m"] = .num(r); e["nearest_distance_m"] = .opt(d)
        case .missingTiles(let t): e["missing_tiles"] = .array(t.map { .string($0.name) })
        default: break
        }
        return .object(["schema_version": .int(routeSummarySchemaVersion), "status": .string("error"), "error": .object(e)])
    }
}
