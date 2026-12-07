import Foundation

/// Routing profile: a port of BRouter's `hiking-mountain.brf` (Poutnik, v1.8.7) plus Cord extensions.
///
/// Loaded from JSON. Every key is optional: a missing key keeps the default of the built-in
/// `hiking-mountain` profile, so a tuning file can contain just the keys you change, e.g.
/// `{"name": "test", "SAC_scale_limit": 4, "consider_elevation": true}`.
///
/// Keys of the BRouter parameters are spelled exactly as the `assign` variables in the .brf
/// (`consider_elevation`, `SAC_scale_limit`, `uphillcostvalue`, …) so values can be copied
/// between the two. Cord extensions live in the nested `"cord"` object.
///
/// Units: "cost" is BRouter's unit — metres of flat, easy way. A costfactor of 1.5 means one metre of
/// this way costs as much as 1.5 m of the ideal way.
public struct RoutingProfile: Sendable, Codable, Hashable {
    /// Free-form name, echoed into the route summary.
    public var name: String

    // MARK: BRouter global context (hiking-mountain.brf, `---context:global`)

    /// `consider_elevation` (brf default false). When true, climbing/descending costs `uphillcostvalue`/
    /// `downhillcostvalue` per metre of height above the cutoff grade, and steps cost 1.0 instead of 3.0.
    /// When false, there is no height cost at all (cutoffs fall back to 1.5 %); only the slightly different
    /// `uphillcostfactor`/`downhillcostfactor` are applied on steep stretches.
    public var considerElevation: Bool
    /// `shortest_way` (0): if true, every way costs 1 + accesspenalty — the plain shortest allowed path.
    /// SAC limits are ignored in this mode (as in BRouter); the Cord `max_sac_scale` still applies.
    public var shortestWay: Bool
    /// `iswet` (0): wet-weather mode, penalises muddy/unpaved surfaces and favours paved ways.
    public var isWet: Bool
    /// `hiking_routes_preference` (0.20): ways that are NOT part of a hiking route relation get their
    /// costfactor multiplied by `1 + hiking_routes_preference`. 0 disables. Reasonable 0.1…2.0.
    public var hikingRoutesPreference: Double
    /// `Offroad_factor` (0.0): > 0 prefers unpaved and penalises main/paved roads, < 0 the opposite.
    /// Also reduces hill costs (×(1 − 0.333·min(3, factor))). Reasonable −2…3.
    public var offroadFactor: Double
    /// `path_preference` (0.0): try 20 to penalise non-path and paved ways.
    public var pathPreference: Double
    /// `SAC_scale_limit` (3): ways with sac_scale above this get `SAC_access_penalty` (not forbidden!).
    public var sacScaleLimit: Int
    /// `SAC_scale_preferred` (1): preferred difficulty; lower levels get (1+K1)^Δ−1, higher (1+K2)^Δ−1 added.
    public var sacScalePreferred: Int
    /// `SAC_access_penalty` (9000): costfactor added above the limit. ≥ 10000 would make it forbidden.
    public var sacAccessPenalty: Double
    /// `SAC_K1` (0.05): penalty base for SAC levels below preferred.
    public var sacK1: Double
    /// `SAC_K2` (0.6): penalty base for SAC levels above preferred.
    public var sacK2: Double
    /// `allow_steps` (true).
    public var allowSteps: Bool
    /// `cost_of_unknown` (2): added for highway types without a dedicated rule (via_ferrata, corridor, platform…).
    public var costOfUnknown: Double
    /// `uphillcostvalue` (7): cost metres per metre of climb above the cutoff grade (only with consider_elevation).
    public var uphillCostValue: Double
    /// `uphillcutoffvalue` (3): grade in % below which climbing is free (only with consider_elevation, else 1.5).
    public var uphillCutoffValue: Double
    /// `downhillcostvalue` (7): as uphill, for descents.
    public var downhillCostValue: Double
    /// `downhillcutoffvalue` (3).
    public var downhillCutoffValue: Double
    /// `elevationpenaltybuffer` (5 m), `elevationmaxbuffer` (10 m), `elevationbufferreduce` (1.0 %):
    /// BRouter's elevation hysteresis buffer. See CostModel for how they map to per-edge costs:
    /// only `elevationbufferreduce` is used (it sets how fast the up/downhill costfactor takes over).
    /// The 5/10 m buffers are covered by the 5 m hysteresis already applied to `gain_m`/`loss_m` in the tiles.
    public var elevationPenaltyBuffer: Double
    public var elevationMaxBuffer: Double
    public var elevationBufferReduce: Double

    /// Cord extensions (not in the .brf).
    public var cord: CordExtensions

    // MARK: -

    public init(name: String = "hiking-mountain") {
        self.name = name
        considerElevation = false
        shortestWay = false
        isWet = false
        hikingRoutesPreference = 0.20
        offroadFactor = 0
        pathPreference = 0
        sacScaleLimit = 3
        sacScalePreferred = 1
        sacAccessPenalty = 9000
        sacK1 = 0.05
        sacK2 = 0.6
        allowSteps = true
        costOfUnknown = 2
        uphillCostValue = 7
        uphillCutoffValue = 3
        downhillCostValue = 7
        downhillCutoffValue = 3
        elevationPenaltyBuffer = 5
        elevationMaxBuffer = 10
        elevationBufferReduce = 1.0
        cord = CordExtensions()
    }

    enum CodingKeys: String, CodingKey {
        case name
        case considerElevation = "consider_elevation"
        case shortestWay = "shortest_way"
        case isWet = "iswet"
        case hikingRoutesPreference = "hiking_routes_preference"
        case offroadFactor = "Offroad_factor"
        case pathPreference = "path_preference"
        case sacScaleLimit = "SAC_scale_limit"
        case sacScalePreferred = "SAC_scale_preferred"
        case sacAccessPenalty = "SAC_access_penalty"
        case sacK1 = "SAC_K1"
        case sacK2 = "SAC_K2"
        case allowSteps = "allow_steps"
        case costOfUnknown = "cost_of_unknown"
        case uphillCostValue = "uphillcostvalue"
        case uphillCutoffValue = "uphillcutoffvalue"
        case downhillCostValue = "downhillcostvalue"
        case downhillCutoffValue = "downhillcutoffvalue"
        case elevationPenaltyBuffer = "elevationpenaltybuffer"
        case elevationMaxBuffer = "elevationmaxbuffer"
        case elevationBufferReduce = "elevationbufferreduce"
        case cord
    }

    public init(from decoder: Decoder) throws {
        self.init()
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func get<T: Decodable>(_ k: CodingKeys, _ v: inout T) throws {
            if let x = try c.decodeIfPresent(FlexibleValue<T>.self, forKey: k) { v = x.value }
        }
        try get(.name, &name)
        try get(.considerElevation, &considerElevation)
        try get(.shortestWay, &shortestWay)
        try get(.isWet, &isWet)
        try get(.hikingRoutesPreference, &hikingRoutesPreference)
        try get(.offroadFactor, &offroadFactor)
        try get(.pathPreference, &pathPreference)
        try get(.sacScaleLimit, &sacScaleLimit)
        try get(.sacScalePreferred, &sacScalePreferred)
        try get(.sacAccessPenalty, &sacAccessPenalty)
        try get(.sacK1, &sacK1)
        try get(.sacK2, &sacK2)
        try get(.allowSteps, &allowSteps)
        try get(.costOfUnknown, &costOfUnknown)
        try get(.uphillCostValue, &uphillCostValue)
        try get(.uphillCutoffValue, &uphillCutoffValue)
        try get(.downhillCostValue, &downhillCostValue)
        try get(.downhillCutoffValue, &downhillCutoffValue)
        try get(.elevationPenaltyBuffer, &elevationPenaltyBuffer)
        try get(.elevationMaxBuffer, &elevationMaxBuffer)
        try get(.elevationBufferReduce, &elevationBufferReduce)
        try get(.cord, &cord)
    }

    /// Loads a profile from JSON (missing keys = `hiking-mountain` defaults) and validates it.
    public static func load(json data: Data) throws -> RoutingProfile {
        let p: RoutingProfile
        do { p = try JSONDecoder().decode(RoutingProfile.self, from: data) } catch {
            throw RoutingError.invalidProfile("\(error)")
        }
        try p.validate()
        return p
    }

    /// Pretty, key-sorted JSON (stable; good as a starting point for tuning files).
    public func jsonData() throws -> Data {
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys]
        return try enc.encode(self)
    }

    /// Checks the constraints that keep the A* heuristic admissible (all additive costs ≥ 0) and value ranges.
    public func validate() throws {
        func req(_ ok: Bool, _ msg: String) throws { if !ok { throw RoutingError.invalidProfile(msg) } }
        let nums: [(String, Double)] = [
            ("hiking_routes_preference", hikingRoutesPreference), ("Offroad_factor", offroadFactor),
            ("path_preference", pathPreference), ("SAC_access_penalty", sacAccessPenalty), ("SAC_K1", sacK1),
            ("SAC_K2", sacK2), ("cost_of_unknown", costOfUnknown), ("uphillcostvalue", uphillCostValue),
            ("uphillcutoffvalue", uphillCutoffValue), ("downhillcostvalue", downhillCostValue),
            ("downhillcutoffvalue", downhillCutoffValue), ("elevationbufferreduce", elevationBufferReduce),
        ]
        for (k, v) in nums { try req(v.isFinite, "\(k) must be finite") }
        try req((0...6).contains(sacScaleLimit), "SAC_scale_limit must be 0…6")
        try req((0...6).contains(sacScalePreferred), "SAC_scale_preferred must be 0…6")
        try req(uphillCostValue >= 0 && downhillCostValue >= 0, "up/downhillcostvalue must be ≥ 0")
        try req(elevationBufferReduce >= 0, "elevationbufferreduce must be ≥ 0")
        try cord.validate()
    }
}

/// Cord-specific extensions. With the defaults here they are all neutral, i.e. the profile behaves like
/// the BRouter .brf. The `cord-mountain` built-in profile switches them on.
public struct CordExtensions: Sendable, Codable, Hashable {
    /// Hard limit: ways with sac_scale above this are forbidden (unlike `SAC_scale_limit`, which only
    /// penalises). 6 = no limit. Applies to every highway type and also in `shortest_way` mode.
    public var maxSacScale: Int
    /// Added to the costfactor by trail_visibility: index 0…5 = excellent, good, intermediate, bad,
    /// horrible, no. BRouter's profile ignores trail_visibility (all 0).
    public var trailVisibilityPenalty: [Double]
    /// One-off cost (metres) for walking an edge tagged ford=* on the way.
    public var fordWayCost: Double
    /// One-off cost (metres) for passing a node with ford=* (not stepping stones).
    public var fordNodeCost: Double
    /// One-off cost (metres) for passing ford=stepping_stones.
    public var steppingStonesNodeCost: Double
    /// Allow highway=via_ferrata. BRouter treats it as an unknown way (costfactor ≈ 2).
    public var allowViaFerrata: Bool
    /// Respect oneway:foot. The .brf sets `badoneway = 0`, i.e. ignores it.
    public var respectOnewayFoot: Bool
    /// Added to the costfactor of informal=yes ways.
    public var informalPenalty: Double
    /// Added to the costfactor of seasonal / winter_road ways.
    public var seasonalPenalty: Double
    /// Added to the costfactor when the steepest grade on the edge in travel direction (max_up or max_down,
    /// 60 m window) exceeds `steepThresholdPermille`.
    public var steepPenalty: Double
    public var steepThresholdPermille: Double
    /// One-off cost (metres) for passing a barrier closed for pedestrians. BRouter: `initialcost` 1000000
    /// in the node context, waived on hiking routes (`nodeaccessgranted`).
    public var blockedBarrierCost: Double
    /// BRouter lets barrier=fence/wall without access tags through; the tiles mark them as blocking.
    /// false = BRouter behaviour (fence/wall pass), true = they cost `blockedBarrierCost` too.
    public var blockFenceWall: Bool
    /// Tobler's hiking function top speed, km/h (reached at −5 % grade). BRouter foot mode uses 6.
    public var walkingSpeedKmh: Double
    /// Grade (‰, 60 m window) from which a stretch is reported as a `steep` warning.
    public var steepWarningPermille: Double
    /// Hysteresis (m) of the filtered ascent/descent in the route summary (`gain_m`/`loss_m`). BRouter 1.7.10
    /// reports `filtered ascend` with 10 m. Summary only: the per-edge `gain_m`/`loss_m` in the tiles (5 m,
    /// used by the cost model) are not affected.
    public var ascentHysteresisM: Double

    public init() {
        maxSacScale = 6
        trailVisibilityPenalty = [0, 0, 0, 0, 0, 0]
        fordWayCost = 0
        fordNodeCost = 0
        steppingStonesNodeCost = 0
        allowViaFerrata = true
        respectOnewayFoot = false
        informalPenalty = 0
        seasonalPenalty = 0
        steepPenalty = 0
        steepThresholdPermille = 1000
        blockedBarrierCost = 1_000_000
        blockFenceWall = false
        walkingSpeedKmh = 6
        steepWarningPermille = 400
        ascentHysteresisM = 10
    }

    enum CodingKeys: String, CodingKey {
        case maxSacScale = "max_sac_scale"
        case trailVisibilityPenalty = "trail_visibility_penalty"
        case fordWayCost = "ford_way_cost"
        case fordNodeCost = "ford_node_cost"
        case steppingStonesNodeCost = "stepping_stones_node_cost"
        case allowViaFerrata = "allow_via_ferrata"
        case respectOnewayFoot = "respect_oneway_foot"
        case informalPenalty = "informal_penalty"
        case seasonalPenalty = "seasonal_penalty"
        case steepPenalty = "steep_penalty"
        case steepThresholdPermille = "steep_threshold_permille"
        case blockedBarrierCost = "blocked_barrier_cost"
        case blockFenceWall = "block_fence_wall"
        case walkingSpeedKmh = "walking_speed_kmh"
        case steepWarningPermille = "steep_warning_permille"
        case ascentHysteresisM = "ascent_hysteresis_m"
    }

    public init(from decoder: Decoder) throws {
        self.init()
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func get<T: Decodable>(_ k: CodingKeys, _ v: inout T) throws {
            if let x = try c.decodeIfPresent(FlexibleValue<T>.self, forKey: k) { v = x.value }
        }
        try get(.maxSacScale, &maxSacScale)
        try get(.trailVisibilityPenalty, &trailVisibilityPenalty)
        try get(.fordWayCost, &fordWayCost)
        try get(.fordNodeCost, &fordNodeCost)
        try get(.steppingStonesNodeCost, &steppingStonesNodeCost)
        try get(.allowViaFerrata, &allowViaFerrata)
        try get(.respectOnewayFoot, &respectOnewayFoot)
        try get(.informalPenalty, &informalPenalty)
        try get(.seasonalPenalty, &seasonalPenalty)
        try get(.steepPenalty, &steepPenalty)
        try get(.steepThresholdPermille, &steepThresholdPermille)
        try get(.blockedBarrierCost, &blockedBarrierCost)
        try get(.blockFenceWall, &blockFenceWall)
        try get(.walkingSpeedKmh, &walkingSpeedKmh)
        try get(.steepWarningPermille, &steepWarningPermille)
        try get(.ascentHysteresisM, &ascentHysteresisM)
    }

    func validate() throws {
        func req(_ ok: Bool, _ msg: String) throws { if !ok { throw RoutingError.invalidProfile(msg) } }
        try req((0...6).contains(maxSacScale), "cord.max_sac_scale must be 0…6")
        try req(trailVisibilityPenalty.count == 6, "cord.trail_visibility_penalty needs 6 values")
        let nonNeg: [(String, Double)] = [
            ("ford_way_cost", fordWayCost), ("ford_node_cost", fordNodeCost),
            ("stepping_stones_node_cost", steppingStonesNodeCost), ("informal_penalty", informalPenalty),
            ("seasonal_penalty", seasonalPenalty), ("steep_penalty", steepPenalty),
            ("blocked_barrier_cost", blockedBarrierCost),
        ] + trailVisibilityPenalty.enumerated().map { ("trail_visibility_penalty[\($0)]", $1) }
        for (k, v) in nonNeg {
            try req(v.isFinite && v >= 0, "cord.\(k) must be ≥ 0 (keeps the A* heuristic admissible)")
        }
        try req(walkingSpeedKmh > 0 && walkingSpeedKmh.isFinite, "cord.walking_speed_kmh must be > 0")
        try req(ascentHysteresisM >= 0 && ascentHysteresisM.isFinite, "cord.ascent_hysteresis_m must be ≥ 0")
    }
}

/// Accepts BRouter-style numbers for booleans (`0`/`1`) and integers written as `3.0`.
struct FlexibleValue<T: Decodable>: Decodable {
    let value: T
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if T.self == Bool.self, let n = try? c.decode(Double.self) {
            value = (n != 0) as! T
        } else if T.self == Int.self, let d = try? c.decode(Double.self), d == d.rounded() {
            value = Int(d) as! T
        } else {
            value = try c.decode(T.self)
        }
    }
}
