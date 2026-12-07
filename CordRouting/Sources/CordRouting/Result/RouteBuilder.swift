import Foundation

enum RouteBuilder {
    /// BRouter's filtered ascent (FORMAT.md §11): oscillations below `h` metres are ignored.
    static func filteredAscent<C: Collection>(_ e: C, hysteresis h: Double) -> Double where C.Element == Double {
        var ascent = 0.0, ehb = 0.0
        var prev: Double?
        for x in e {
            if let p = prev {
                ehb += x - p
                if ehb > 0 { ascent += ehb; ehb = 0 } else if ehb < -h { ehb = -h }
            }
            prev = x
        }
        return ascent
    }

    /// BRouter's travel-time elevation buffer (`StdPath.calcIncline`, v1.7.10): dead zone ±3 m, decay length 100 m.
    static let inclineDeadZoneM = 3.0
    static let inclineDecayM = 100.0

    /// Walking time by Tobler's hiking function, as BRouter does in foot mode (`StdPath.computeKinematic`):
    /// v = vmax · exp(−3.5 · |s + 0.05|) per segment of the route line, where the grade `s` is not the raw
    /// Δh/Δd of the segment but comes from a smoothed elevation buffer (`calcIncline`):
    ///
    ///     buf += Δh                                  (Δh = 0 where either point has no elevation)
    ///     shift = −3 if buf > 3, +3 if buf < −3, else 0
    ///     buf' = (buf + shift) · exp(−d / 100) − shift
    ///     s = (buf − buf') / d;  buf = buf'
    ///
    /// Height within ±3 m of the current level never turns into grade, larger changes are spread over ~100 m.
    /// Tobler is convex, so raw per-segment grades of a noisy DEM systematically lengthen the time.
    /// The buffer starts at 0 for every collection passed in: call once per leg, as BRouter resets
    /// `elevation_buffer` (`resetState`) for every leg it routes.
    static func toblerSeconds<C: Collection>(_ pts: C, vmaxKmh: Double) -> Double where C.Element == RoutePoint {
        var t = 0.0, buf = 0.0
        var prev: RoutePoint?
        for b in pts {
            defer { prev = b }
            guard let a = prev else { continue }
            if let ea = a.ele, let eb = b.ele { buf += eb - ea }
            let d = Geo.distance(lon1: a.lon, lat1: a.lat, lon2: b.lon, lat2: b.lat)
            guard d > 0 else { continue }
            let shift = buf > inclineDeadZoneM ? -inclineDeadZoneM : buf < -inclineDeadZoneM ? inclineDeadZoneM : 0
            let next = (buf + shift) * exp(-d / inclineDecayM) - shift
            let s = (buf - next) / d
            buf = next
            let v = vmaxKmh * exp(-3.5 * abs(s + 0.05)) / 3.6
            t += d / v
        }
        return t
    }

    struct Piece {
        let attrs: WayAttributes
        let factors: WayCostFactors
        let startIndex: Int
        let endIndex: Int
        let length: Double
        let gain: Double
        let loss: Double
        let maxUp: Int
        let maxDown: Int
        let edgeFlags: EdgeFlags
    }

    static func build(ctx: SearchContext, legs: [LegResult], endpoints: [Endpoint], inputs: [Coordinate],
                      profile: RoutingProfile, elapsedMs: Double) -> Route {
        let model = ctx.model
        var coords: [RoutePoint] = []
        var pieces: [Piece] = []
        var features: [RouteFeature] = []
        var nodeWarnings: [RouteWarning] = []
        var routeLegs: [RouteLeg] = []

        func append(_ p: RoutePoint) {
            if let l = coords.last, l.lon == p.lon, l.lat == p.lat { return }
            coords.append(p)
        }

        for (li, leg) in legs.enumerated() {
            let legStart = max(coords.count - 1, 0)
            if li == 0 || coords.isEmpty {
                let ep = endpoints[li]
                let tile = ctx.slots[ep.slot].tile
                append(interpolate(tile, ep.edge, ep.pos))
            }
            for tr in leg.traversals {
                let tile = ctx.slots[tr.slot].tile
                let e = tr.edge
                let s = tile.edgeGeomStart(e), n = tile.edgeGeomCount(e)
                let start = max(coords.count - 1, 0)
                if tr.from != tr.to {
                    append(interpolate(tile, e, tr.from))
                    let fwd = tr.to > tr.from
                    if fwd {
                        var k = Int(tr.from.rounded(.down)) + 1
                        while Double(k) < tr.to { append(point(tile, s + k)); k += 1 }
                    } else {
                        var k = Int(tr.from.rounded(.up)) - 1
                        while Double(k) > tr.to { append(point(tile, s + k)); k -= 1 }
                    }
                    append(interpolate(tile, e, tr.to))
                    let end = coords.count - 1
                    var len = 0.0
                    if end > start {
                        for q in (start + 1)...end {
                            len += Geo.distance(lon1: coords[q - 1].lon, lat1: coords[q - 1].lat,
                                                lon2: coords[q].lon, lat2: coords[q].lat)
                        }
                    }
                    let f = abs(Geometry.fraction(tile: tile, edge: e, position: tr.to)
                                - Geometry.fraction(tile: tile, edge: e, position: tr.from))
                    let rev = !fwd
                    let g = Double(rev ? tile.edgeLoss(e) : tile.edgeGain(e)) * f
                    let l = Double(rev ? tile.edgeGain(e) : tile.edgeLoss(e)) * f
                    let attrs = tile.attributes(tile.edgeAttrIndex(e))
                    pieces.append(Piece(attrs: attrs, factors: model.factors(attrs), startIndex: start, endIndex: end,
                                        length: len, gain: g, loss: l,
                                        maxUp: Int(rev ? tile.edgeMaxDown(e) : tile.edgeMaxUp(e)),
                                        maxDown: Int(rev ? tile.edgeMaxUp(e) : tile.edgeMaxDown(e)),
                                        edgeFlags: EdgeFlags(rawValue: tile.edgeFlagsRaw(e))))
                    _ = n
                }
                // node reached at the end of the traversal
                if let es = tr.endSlot {
                    let nt = ctx.slots[es].tile
                    let raw = nt.nodeFlagsRaw(tr.endIdx)
                    let fl = NodeFlags(rawValue: UInt8(raw & 0xFF))
                    let idx = coords.count - 1
                    let barrier = UInt8(raw >> 8)
                    if fl.contains(.mountainPass) { features.append(RouteFeature(kind: .mountainPass, index: idx, detail: nil)) }
                    if barrier != 0 {
                        features.append(RouteFeature(kind: .barrier, index: idx, detail: Enums.barrierName(barrier)))
                    }
                    if fl.contains(.ford) {
                        features.append(RouteFeature(kind: .ford, index: idx, detail: nil))
                        nodeWarnings.append(RouteWarning(kind: .ford, startIndex: idx, endIndex: idx, lengthM: 0, detail: "node"))
                    }
                    if fl.contains(.steppingStones) {
                        features.append(RouteFeature(kind: .steppingStones, index: idx, detail: nil))
                        nodeWarnings.append(RouteWarning(kind: .steppingStones, startIndex: idx, endIndex: idx, lengthM: 0, detail: nil))
                    }
                    if fl.contains(.barrierBlocksFoot) {
                        nodeWarnings.append(RouteWarning(kind: .blockedBarrier, startIndex: idx, endIndex: idx, lengthM: 0,
                                                         detail: Enums.barrierName(barrier)))
                    }
                }
            }
            let legEnd = max(coords.count - 1, 0)
            var legLen = 0.0
            if legEnd > legStart {
                for q in (legStart + 1)...legEnd {
                    legLen += Geo.distance(lon1: coords[q - 1].lon, lat1: coords[q - 1].lat, lon2: coords[q].lon, lat2: coords[q].lat)
                }
            }
            routeLegs.append(RouteLeg(startIndex: legStart, endIndex: legEnd, lengthM: legLen, cost: leg.cost,
                                      settledNodes: leg.settled))
        }
        if coords.count == 1 { coords.append(coords[0]) }   // degenerate (start == goal): still a valid line

        // stats
        var length = 0.0
        for q in 1..<coords.count {
            length += Geo.distance(lon1: coords[q - 1].lon, lat1: coords[q - 1].lat, lon2: coords[q].lon, lat2: coords[q].lat)
        }
        let eles = coords.compactMap(\.ele)
        let hyst = profile.cord.ascentHysteresisM
        let stats = RouteStats(
            lengthM: length,
            gainM: filteredAscent(eles, hysteresis: hyst),
            lossM: filteredAscent(eles.reversed(), hysteresis: hyst),
            gainEdgeSumM: pieces.reduce(0) { $0 + $1.gain },
            lossEdgeSumM: pieces.reduce(0) { $0 + $1.loss },
            durationS: routeLegs.isEmpty
                ? toblerSeconds(coords, vmaxKmh: profile.cord.walkingSpeedKmh)
                : routeLegs.reduce(0) {
                    $0 + toblerSeconds(coords[$1.startIndex...$1.endIndex], vmaxKmh: profile.cord.walkingSpeedKmh)
                },
            cost: legs.reduce(0) { $0 + $1.cost },
            minElevationM: eles.min(), maxElevationM: eles.max())

        let missing = ctx.missing.sorted()
        var warnings = mergeWarnings(pieces.flatMap { RouteBuilder.warnings(for: $0, profile: profile) }) + nodeWarnings
        if !missing.isEmpty {
            warnings.append(RouteWarning(kind: .missingTiles, startIndex: 0, endIndex: coords.count - 1, lengthM: length,
                                         detail: missing.map(\.name).joined(separator: ",")))
        }
        warnings.sort { ($0.startIndex, $0.kind.rawValue) < ($1.startIndex, $1.kind.rawValue) }

        let wps = zip(inputs, endpoints).map { inp, ep in
            SnappedWaypoint(input: inp, snapped: ep.point, distanceM: ep.snapDistance, tile: ctx.slots[ep.slot].tile.id)
        }
        return Route(profileName: profile.name, coordinates: coords, stats: stats, waypoints: wps, legs: routeLegs,
                     segments: segments(pieces), warnings: warnings, features: features, missingTiles: missing,
                     search: SearchStats(settledNodes: legs.reduce(0) { $0 + $1.settled },
                                         tilesUsed: ctx.slots.map(\.tile.id).sorted(), elapsedMs: elapsedMs))
    }

    static func point(_ tile: CRDGTile, _ i: Int) -> RoutePoint {
        RoutePoint(lon: Double(tile.pointLonE7(i)) / 1e7, lat: Double(tile.pointLatE7(i)) / 1e7, ele: tile.pointElevation(i))
    }

    /// Point at a fractional geometry position (linear in lon/lat and elevation).
    static func interpolate(_ tile: CRDGTile, _ e: Int, _ pos: Double) -> RoutePoint {
        let s = tile.edgeGeomStart(e), n = tile.edgeGeomCount(e)
        let j = min(max(Int(pos.rounded(.down)), 0), n - 1)
        let t = pos - Double(j)
        if t <= 0 || j == n - 1 { return point(tile, s + j) }
        let a = point(tile, s + j), b = point(tile, s + j + 1)
        let ele: Double? = switch (a.ele, b.ele) {
        case let (x?, y?): x + t * (y - x)
        case let (x?, nil): x
        case let (nil, y?): y
        default: nil
        }
        // interpolate in e7 integers like the snapper, to land exactly on the projected point
        let lon = Double(tile.pointLonE7(s + j)) / 1e7 + t * Double(tile.pointLonE7(s + j + 1) - tile.pointLonE7(s + j)) / 1e7
        let lat = Double(tile.pointLatE7(s + j)) / 1e7 + t * Double(tile.pointLatE7(s + j + 1) - tile.pointLatE7(s + j)) / 1e7
        return RoutePoint(lon: lon, lat: lat, ele: ele)
    }

    static func gradeClass(_ p: Piece) -> Int {
        guard p.length > 0 else { return 0 }
        let g = abs(p.gain - p.loss) / p.length * 100
        return g < 5 ? 0 : g < 10 ? 1 : g < 15 ? 2 : g < 25 ? 3 : 4
    }

    static func flagNames(_ a: WayAttributes) -> [String] {
        var f: [String] = []
        if a.flags.contains(.bridge) { f.append("bridge") }
        if a.flags.contains(.tunnel) { f.append("tunnel") }
        if a.flags.contains(.ford) { f.append("ford") }
        if a.flags.contains(.informal) { f.append("informal") }
        if a.flags.contains(.seasonal) { f.append("seasonal") }
        if a.flags.contains(.area) { f.append("area") }
        return f
    }

    static func segments(_ pieces: [Piece]) -> [RouteSegment] {
        var out: [RouteSegment] = []
        for p in pieces {
            let a = p.attrs
            let seg = RouteSegment(startIndex: p.startIndex, endIndex: p.endIndex, lengthM: p.length, gainM: p.gain,
                                   lossM: p.loss, avgGradePercent: 0, maxUpPermille: p.maxUp, maxDownPermille: p.maxDown,
                                   gradeClass: gradeClass(p), highway: a.highwayName, sacScale: Int(a.sacScale),
                                   trailVisibility: a.trailVisibilityName, surface: a.surfaceName,
                                   tracktype: a.tracktypeName, hikingRoute: a.isHikingRoute, flags: flagNames(a))
            if var last = out.last, last.endIndex == seg.startIndex, last.highway == seg.highway,
               last.sacScale == seg.sacScale, last.trailVisibility == seg.trailVisibility, last.surface == seg.surface,
               last.tracktype == seg.tracktype, last.hikingRoute == seg.hikingRoute, last.flags == seg.flags,
               last.gradeClass == seg.gradeClass {
                last.endIndex = seg.endIndex
                last.lengthM += seg.lengthM
                last.gainM += seg.gainM
                last.lossM += seg.lossM
                last.maxUpPermille = max(last.maxUpPermille, seg.maxUpPermille)
                last.maxDownPermille = max(last.maxDownPermille, seg.maxDownPermille)
                out[out.count - 1] = last
            } else {
                out.append(seg)
            }
        }
        for i in out.indices where out[i].lengthM > 0 {
            out[i].avgGradePercent = (out[i].gainM - out[i].lossM) / out[i].lengthM * 100
        }
        return out
    }

    static func warnings(for p: Piece, profile: RoutingProfile) -> [RouteWarning] {
        let a = p.attrs
        var w: [RouteWarning] = []
        func add(_ k: RouteWarning.Kind, _ d: String? = nil) {
            w.append(RouteWarning(kind: k, startIndex: p.startIndex, endIndex: p.endIndex, lengthM: p.length, detail: d))
        }
        if let s = a.sac, s >= 4 { add(.sacT4Plus, "T\(s)") }
        if p.factors.aboveSacLimit { add(.sacAboveLimit, a.sacScaleName) }
        if (4...6).contains(a.trailVisibility) { add(.poorTrailVisibility, a.trailVisibilityName) }
        if a.flags.contains(.ford) { add(.ford, "way") }
        if a.highway == Enums.Highway.viaFerrata { add(.viaFerrata) }
        if Double(max(p.maxUp, p.maxDown)) >= profile.cord.steepWarningPermille {
            add(.steep, p.maxUp >= p.maxDown ? "up" : "down")
        }
        if p.edgeFlags.contains(.noElevation) { add(.noElevation) }
        return w
    }

    /// Joins consecutive warnings of the same kind and detail that touch each other.
    static func mergeWarnings(_ ws: [RouteWarning]) -> [RouteWarning] {
        var open: [String: Int] = [:]
        var out: [RouteWarning] = []
        for w in ws {
            let k = w.kind.rawValue + "|" + (w.detail ?? "")
            if let i = open[k], out[i].endIndex == w.startIndex {
                out[i].endIndex = w.endIndex
                out[i].lengthM += w.lengthM
            } else {
                open[k] = out.count
                out.append(w)
            }
        }
        return out
    }
}
