import Foundation

/// A point of the route line. `ele` in metres (nil where the DEM had no data).
public struct RoutePoint: Sendable, Codable, Hashable {
    public var lon: Double
    public var lat: Double
    public var ele: Double?
    public var coordinate: Coordinate { Coordinate(lon: lon, lat: lat) }
}

public struct RouteStats: Sendable, Codable, Hashable {
    /// Length along the route line, metres.
    public var lengthM: Double
    /// Ascent/descent: BRouter-style filtered ascent (FORMAT.md §11) over the concatenated point elevations
    /// of the whole route, hysteresis `cord.ascent_hysteresis_m` (10 m, as BRouter's `filtered ascend`).
    /// This is what to show the user.
    public var gainM: Double
    public var lossM: Double
    /// Sum of per-edge filtered gain/loss (what the cost function sees; slightly larger, §11).
    public var gainEdgeSumM: Double
    public var lossEdgeSumM: Double
    /// Walking time by Tobler's hiking function on BRouter's smoothed grade, seconds (see `RouteBuilder.toblerSeconds`).
    public var durationS: Double
    /// Total routing cost (BRouter units: metres of ideal way).
    public var cost: Double
    public var minElevationM: Double?
    public var maxElevationM: Double?
}

/// A run of consecutive edges with the same attributes, for colouring the line.
/// `startIndex...endIndex` index `Route.coordinates` (inclusive; neighbours share their boundary point).
public struct RouteSegment: Sendable, Codable, Hashable {
    public var startIndex: Int
    public var endIndex: Int
    public var lengthM: Double
    public var gainM: Double
    public var lossM: Double
    /// (gain − loss) / length, percent.
    public var avgGradePercent: Double
    /// Steepest up/down grade in travel direction over a 60 m window, ‰.
    public var maxUpPermille: Int
    public var maxDownPermille: Int
    /// 0: < 5 %, 1: 5–10 %, 2: 10–15 %, 3: 15–25 %, 4: ≥ 25 % (by |gain − loss| / length of the edges).
    public var gradeClass: Int
    public var highway: String?
    /// 0 = none, 1…6 = T1…T6, 255 = unrecognised.
    public var sacScale: Int
    public var trailVisibility: String?
    public var surface: String?
    public var tracktype: String?
    public var hikingRoute: Bool
    /// bridge, tunnel, ford, informal, seasonal, area
    public var flags: [String]
}

public struct RouteWarning: Sendable, Codable, Hashable {
    public enum Kind: String, Sendable, Codable, CaseIterable {
        /// sac_scale T4 or harder.
        case sacT4Plus = "sac_t4_plus"
        /// sac_scale above the profile's `SAC_scale_limit` (penalised but used).
        case sacAboveLimit = "sac_above_limit"
        /// trail_visibility bad / horrible / no.
        case poorTrailVisibility = "poor_trail_visibility"
        /// ford on the way or at a node.
        case ford
        case steppingStones = "stepping_stones"
        /// steepest grade ≥ `cord.steep_warning_permille`.
        case steep
        case viaFerrata = "via_ferrata"
        /// passes a barrier closed for pedestrians.
        case blockedBarrier = "blocked_barrier"
        /// edges without elevation data.
        case noElevation = "no_elevation"
        /// the search ran into tiles that are not downloaded; the route may not be optimal.
        case missingTiles = "missing_tiles"
    }
    public var kind: Kind
    public var startIndex: Int
    public var endIndex: Int
    public var lengthM: Double
    public var detail: String?
}

/// Notable nodes on the route.
public struct RouteFeature: Sendable, Codable, Hashable {
    public enum Kind: String, Sendable, Codable { case mountainPass = "mountain_pass", barrier, ford, steppingStones = "stepping_stones" }
    public var kind: Kind
    public var index: Int
    public var detail: String?
}

public struct SnappedWaypoint: Sendable, Codable, Hashable {
    public var input: Coordinate
    public var snapped: Coordinate
    public var distanceM: Double
    public var tile: TileID
}

public struct RouteLeg: Sendable, Codable, Hashable {
    public var startIndex: Int
    public var endIndex: Int
    public var lengthM: Double
    public var cost: Double
    public var settledNodes: Int
}

public struct SearchStats: Sendable, Codable, Hashable {
    public var settledNodes: Int
    public var tilesUsed: [TileID]
    public var elapsedMs: Double
}

public struct Route: Sendable, Codable, Hashable {
    public var profileName: String
    public var coordinates: [RoutePoint]
    public var stats: RouteStats
    public var waypoints: [SnappedWaypoint]
    public var legs: [RouteLeg]
    public var segments: [RouteSegment]
    public var warnings: [RouteWarning]
    public var features: [RouteFeature]
    /// Downloadable tiles the search wanted but could not open (route still found).
    public var missingTiles: [TileID]
    public var search: SearchStats
}
