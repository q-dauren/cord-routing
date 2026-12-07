import Foundation

/// Costfactors of one way (ATTR record) under a profile — the result of BRouter's `---context:way`.
public struct WayCostFactors: Sendable, Hashable {
    /// `costfactor`, `uphillcostfactor`, `downhillcostfactor` (all ≥ 1 by the `max 1.0` in the .brf).
    public var costfactor: Double
    public var uphill: Double
    public var downhill: Double
    /// `accesspenalty` (0, 4, 10, 12, 16 or 100000).
    public var accessPenalty: Double
    /// `SAC_scale_penalty` as used by the profile.
    public var sacPenalty: Double
    /// Way is forbidden: BRouter costfactor ≥ 10000, or a Cord hard limit.
    public var forbidden: Bool
    /// sac_scale above `SAC_scale_limit` (soft-penalised with `SAC_access_penalty`).
    public var aboveSacLimit: Bool
    /// Way is part of a hiking/foot route relation (`any_hiking_route`).
    public var hikingRoute: Bool
}

/// Per-edge cost entry precomputed for every ATTR record of a tile (hot loop uses only this).
struct CostEntry {
    var forbidden: Bool
    var cf: Double
    var cfUp: Double
    var cfDown: Double
    /// travel a→b not allowed / b→a not allowed (oneway:foot, Cord extension)
    var blockForward: Bool
    var blockBackward: Bool
    var hikingRoute: Bool
    /// fixed extra cost per traversal (ford on the way)
    var fixed: Double
}

/// The cost model: BRouter way logic + elevation handling + Cord extensions.
///
/// Edge cost (travel direction, length L, filtered gain/loss of the edge):
/// ```
/// upEx   = max(0, gain − upCutoff·L)        downEx = max(0, loss − downCutoff·L)
/// upW    = clamp(upEx / (reduce·L), 0, 1)   downW  = clamp(downEx / (reduce·L), 0, 1),  scaled so upW+downW ≤ 1
/// cfEff  = cfUp·upW + cf·(1 − upW − downW) + cfDown·downW  (+ steep penalty)
/// cost   = L·cfEff + uphillcost·upEx + downhillcost·downEx + fixed
/// ```
/// This is the per-edge equivalent of BRouter's StdPath elevation buffers (`ehbu`/`ehbd`): BRouter adds
/// `Δh − dist·cutoff` to a buffer, drains everything above `elevationmaxbuffer` (and at rate
/// `elevationbufferreduce` above `elevationpenaltybuffer`) and charges the drained metres with
/// `up/downhillcost`; the drained share of the reduce capacity is the weight of `up/downhillcostfactor`.
/// In a sustained climb the buffer is saturated and the two models agree exactly. What is not modelled
/// is the ≤ 10 m "debt" carried between edges; its role (ignoring small DEM bumps) is played by the 5 m
/// hysteresis filter already applied to `gain_m`/`loss_m` in the tiles (a port of BRouter's filter).
/// Being per-edge (no path state) keeps A* exact, which BRouter's path-dependent buffers are not.
struct CostModel {
    let profile: RoutingProfile
    let upCost: Double, downCost: Double
    /// cutoff grades as fractions (1.5 % → 0.015)
    let upCutoff: Double, downCutoff: Double
    /// `elevationbufferreduce` as a fraction
    let reduce: Double
    let steepPenalty: Double
    let steepThreshold: UInt16
    let extensionsActive: Bool

    /// Lower bound of the cost of one metre of any edge. Every costfactor passes through the .brf's
    /// `max 1.0` (or is 1 + accesspenalty in shortest_way mode), and all other terms are ≥ 0
    /// (enforced by `RoutingProfile.validate`), so this holds for every profile.
    static let minCostPerMeter = 1.0
    /// BRouter: costfactor ≥ 10000 means the way is not routable ("100000 = forbidden").
    static let forbiddenThreshold = 10000.0

    init(profile p: RoutingProfile) {
        profile = p
        // hiking-mountain.brf global context
        let offroadHill = 0.3333 * min(3, max(0, p.offroadFactor))     // Offroad_hillcostfactor
        upCost = p.considerElevation ? (1 - offroadHill) * p.uphillCostValue : 0
        downCost = p.considerElevation ? (1 - offroadHill) * p.downhillCostValue : 0
        upCutoff = (p.considerElevation ? p.uphillCutoffValue : 1.5) / 100
        downCutoff = (p.considerElevation ? p.downhillCutoffValue : 1.5) / 100
        reduce = p.elevationBufferReduce / 100
        extensionsActive = !p.shortestWay
        steepPenalty = extensionsActive ? p.cord.steepPenalty : 0
        steepThreshold = p.cord.steepPenalty > 0 ? UInt16(clamping: Int(p.cord.steepThresholdPermille.rounded())) : .max
    }

    // MARK: BRouter way context

    /// Evaluates the `---context:way` of hiking-mountain.brf for one ATTR record.
    /// Tags that the tiles do not carry (bicycle, vehicle, motorroad, sidewalk, mtb:scale, route=ferry,
    /// estimated_*_class) are treated as absent, as BRouter would for a way without them.
    static func brouter(_ a: WayAttributes, _ p: RoutingProfile) -> WayCostFactors {
        typealias H = Enums.Highway
        typealias S = Enums.Surface
        let hw = a.highway, sf = a.surface
        let surfaceAbsent = sf == 0
        let ispaved = sf == S.paved || sf == S.asphalt || sf == S.concrete || sf == S.pavingStones
        let isunpaved = !(surfaceAbsent || ispaved || sf == S.fineGravel || sf == S.cobblestone)
        let anyHikingRoute = a.isHikingRoute
        let isLDHR = anyHikingRoute && p.hikingRoutesPreference != 0
        let ismuddy = (isunpaved || surfaceAbsent) && p.isWet && !(sf == S.gravel || sf == S.pebblestone)
        let issidewalk = false
        let istrack = hw == H.track || hw == H.road || hw == H.path || hw == H.footway
        let ismainroad = [H.motorway, H.motorwayLink, H.trunk, H.trunkLink, H.primary, H.primaryLink, H.secondary,
                          H.secondaryLink, H.tertiary, H.tertiaryLink, H.unclassified].contains(hw)

        // access (no bicycle/vehicle/motorroad tags in the tiles)
        let access = a.access, foot = a.foot
        let defaultaccess = access == 0 ? true : !(access == Enums.Access.privateValue || access == Enums.Access.no)
        let bikeaccess = defaultaccess
        let footIsNoOrSidepath = foot == Enums.Access.no || foot == Enums.Access.useSidepath
        let footaccess = issidewalk || (bikeaccess && !footIsNoOrSidepath)
            || (foot == 0 ? defaultaccess : !(footIsNoOrSidepath || foot == Enums.Access.privateValue))
        let accesspenalty: Double = footaccess ? 0 : bikeaccess ? 4 : foot == Enums.Access.useSidepath ? 10
            : anyHikingRoute ? 12 : 100000

        // SAC (mtb:scale is not in the tiles → SAC 0 when sac_scale is absent or unrecognised)
        let sac = a.sac ?? 0
        let sacAccess = a.sacScale == 0 ? true : max(p.sacScaleLimit, sac) == p.sacScaleLimit
        let sacPenalty: Double
        if !sacAccess {
            sacPenalty = p.sacAccessPenalty
        } else if sac == p.sacScalePreferred {
            sacPenalty = 0
        } else if sac < p.sacScalePreferred {
            sacPenalty = pow(1 + p.sacK1, Double(p.sacScalePreferred - sac)) - 1
        } else {
            sacPenalty = pow(1 + p.sacK2, Double(sac - p.sacScalePreferred)) - 1
        }

        let tt = a.tracktype
        let tracktypePenalty: Double = !istrack ? 0 : tt == 1 ? 0.1 : tt == 2 ? 0.05 : 0
        let surfacePenalty: Double = {
            if !istrack || ispaved || sf == S.cobblestone { return 0 }
            if [S.fineGravel, S.ground, S.earth, S.unpaved, S.grass, S.compacted].contains(sf) { return 0 }
            if sf == S.dirt || sf == S.sand { return 0.1 }
            if surfaceAbsent { return 0 }
            if sf == S.gravel || sf == S.pebblestone { return 0.2 }
            return 0
        }()
        let wetPenalty: Double = {
            if !p.isWet { return 0 }
            if ismainroad { return -0.1 }
            let row: (Double, Double, Double)   // (paved, muddy, other)
            switch tt {
            case 1: row = (-0.2, 0.2, 0.1)
            case 2: row = (-0.1, 0.4, 0.2)
            case 3: row = (-0.0, 0.8, 0.3)
            case 4: row = (0.1, 1.5, 0.5)
            case 5: row = (0.2, 2.5, 1.0)
            default: row = (-0.2, 2.5, 1.0)
            }
            return ispaved ? row.0 : ismuddy ? row.1 : row.2
        }()
        let offroadForRoad: Double = {
            let of = p.offroadFactor
            if of == 0 { return 0 }
            if ismainroad { return of }
            if ispaved || [H.residential, H.livingStreet, H.service, H.pedestrian].contains(hw) { return 0.33 * of }
            if !isunpaved { return -0.33 * of }
            return -1 * of * (1 + 0.33 * sacPenalty)
        }()
        let nonpathPenalty: Double = {
            let pp = p.pathPreference
            if pp == 0 { return 0 }
            if !istrack { return pp }
            if ispaved { return pp * 0.5 }
            if (!isunpaved && hw != H.path) || tt == 1 || tt == 2 { return pp * 0.25 }
            let good = isunpaved && hw == H.path && (tt == 1 || tt == 2)
                && !(sf == S.gravel || sf == S.cobblestone || sf == S.pebblestone)
            if !good { return pp * 0.125 }
            return 0
        }()

        let base: Double = {
            let wet = p.isWet
            func sw(_ muddy: Double, _ wetV: Double, _ dry: Double) -> Double { ismuddy ? muddy : wet ? wetV : dry }
            switch hw {
            case 0: return 100000
            case H.steps: return p.allowSteps ? (p.considerElevation ? 1.0 : 3.0) : 100000
            case H.pedestrian: return ismuddy ? 1.3 : 1.0
            case H.bridleway: return sw(2.5, 1.4, 1.2)
            case H.cycleway: return sw(1.4, 1.0, 1.1)
            case H.residential, H.livingStreet: return sw(1.5, 1.0, 1.1)
            case H.service: return sw(1.5, 1.1, 1.2)
            case _ where istrack: return 1 + tracktypePenalty + surfacePenalty + wetPenalty + sacPenalty
            case H.motorway, H.motorwayLink: return 100000
            case H.trunk, H.trunkLink: return wet ? (issidewalk ? 1.5 : 10) : (issidewalk ? 2.0 : 20)
            case H.primary, H.primaryLink: return wet ? (issidewalk ? 1.5 : 5) : (issidewalk ? 2.0 : 10)
            case H.secondary, H.secondaryLink: return wet ? (issidewalk ? 1.2 : 2.5) : (issidewalk ? 1.5 : 4.0)
            case H.tertiary, H.tertiaryLink: return wet ? (issidewalk ? 1.1 : 1.5) : (issidewalk ? 1.2 : 2.5)
            case H.unclassified: return ismuddy ? 3.0 : wet ? (issidewalk ? 1.0 : 1.3) : (issidewalk ? 1.1 : 1.5)
            default: return p.costOfUnknown + (ismuddy ? 0.5 : 0)
            }
        }()

        let cf, up, down: Double
        if p.shortestWay {
            cf = 1 + accesspenalty; up = cf; down = cf
        } else {
            let raw = nonpathPenalty + accesspenalty + base
            let raw2 = (p.hikingRoutesPreference == 0 || isLDHR) ? raw : raw * (1 + max(0, p.hikingRoutesPreference))
            cf = max(1.0, raw2 + offroadForRoad)
            let downAdd: Double = ismuddy ? 0.5 : sf == S.grass ? -0.2 : ispaved ? 0.2
                : (sf == S.gravel || sf == S.pebblestone || sf == S.fineGravel) ? 0.3 : 0
            let upAdd: Double = ismuddy ? 0.3 : sf == S.grass ? 0.1 : ispaved ? -0.1
                : (sf == S.gravel || sf == S.pebblestone || sf == S.fineGravel) ? 0.2 : 0
            down = max(1.0, raw2 + offroadForRoad + downAdd)
            up = max(1.0, raw2 + offroadForRoad + upAdd)
        }
        return WayCostFactors(costfactor: cf, uphill: up, downhill: down, accessPenalty: accesspenalty,
                              sacPenalty: sacPenalty, forbidden: cf >= forbiddenThreshold,
                              aboveSacLimit: !sacAccess, hikingRoute: anyHikingRoute)
    }

    /// BRouter factors + Cord extensions for one ATTR record.
    func factors(_ a: WayAttributes) -> WayCostFactors {
        var f = Self.brouter(a, profile)
        let c = profile.cord
        if let s = a.sac, s > c.maxSacScale { f.forbidden = true }
        if a.highway == Enums.Highway.viaFerrata && !c.allowViaFerrata { f.forbidden = true }
        if extensionsActive {
            var add = 0.0
            if (1...6).contains(a.trailVisibility) { add += c.trailVisibilityPenalty[Int(a.trailVisibility) - 1] }
            if a.flags.contains(.informal) { add += c.informalPenalty }
            if a.flags.contains(.seasonal) { add += c.seasonalPenalty }
            f.costfactor += add; f.uphill += add; f.downhill += add
        }
        return f
    }

    func entry(_ a: WayAttributes) -> CostEntry {
        let f = factors(a)
        let ow = profile.cord.respectOnewayFoot
        return CostEntry(forbidden: f.forbidden, cf: f.costfactor, cfUp: f.uphill, cfDown: f.downhill,
                         blockForward: ow && a.flags.contains(.onewayBackward),
                         blockBackward: ow && a.flags.contains(.onewayForward),
                         hikingRoute: f.hikingRoute,
                         fixed: extensionsActive && a.flags.contains(.ford) ? profile.cord.fordWayCost : 0)
    }

    func table(for tile: CRDGTile) -> [CostEntry] {
        (0..<tile.attrCount).map { entry(tile.attributes($0)) }
    }

    /// Cost of travelling `length` metres of an edge (or part of it) in travel direction.
    @inline(__always)
    func edgeCost(_ c: CostEntry, length L: Double, gain: Double, loss: Double, maxUp: UInt16, maxDown: UInt16) -> Double {
        let upEx = max(0, gain - upCutoff * L)
        let downEx = max(0, loss - downCutoff * L)
        var upW = 0.0, downW = 0.0
        let cap = reduce * L
        if upEx > 0 { upW = cap > 0 ? min(1, upEx / cap) : 1 }
        if downEx > 0 { downW = cap > 0 ? min(1, downEx / cap) : 1 }
        let sumW = upW + downW
        if sumW > 1 { upW /= sumW; downW /= sumW }
        var cf = c.cfUp * upW + c.cf * (1 - upW - downW) + c.cfDown * downW
        if maxUp > steepThreshold || maxDown > steepThreshold { cf += steepPenalty }
        return L * cf + upCost * upEx + downCost * downEx + c.fixed
    }

    /// One-off cost of passing a graph node (BRouter `---context:node` + Cord extensions).
    @inline(__always)
    func nodeCost(flags raw: UInt16, viaHikingRoute: Bool) -> Double {
        let low = raw & 0xFF
        if low & 0x0E == 0 { return 0 }       // fast path: no ford/stepping stones/blocked barrier
        var cost = 0.0
        let f = NodeFlags(rawValue: UInt8(low))
        if f.contains(.barrierBlocksFoot) && !viaHikingRoute {
            let barrier = UInt8(raw >> 8)
            let fenceWall = barrier == Enums.barrierFence || barrier == Enums.barrierWall
            if !fenceWall || profile.cord.blockFenceWall { cost += profile.cord.blockedBarrierCost }
        }
        if extensionsActive {
            if f.contains(.ford) { cost += profile.cord.fordNodeCost }
            if f.contains(.steppingStones) { cost += profile.cord.steppingStonesNodeCost }
        }
        return cost
    }
}

extension RoutingProfile {
    /// Costfactors this profile assigns to a way (for inspection, tests and comparison with BRouter).
    public func costFactors(for attributes: WayAttributes) -> WayCostFactors {
        CostModel(profile: self).factors(attributes)
    }
}
