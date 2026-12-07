import Foundation

/// EDGE record (FORMAT.md §7), decoded field by field from little-endian bytes.
public struct EdgeRecord: Sendable, Hashable {
    public var aNode: UInt32
    public var bNode: UInt32
    public var aTile: TileID
    public var bTile: TileID
    public var geomStart: UInt32
    public var geomCount: UInt16
    public var attrIndex: UInt16
    public var length: Float
    public var gain: Float
    public var loss: Float
    public var maxUpPermille: UInt16
    public var maxDownPermille: UInt16
    public var flags: EdgeFlags

    public var a: NodeRef { NodeRef(tile: aTile, index: aNode) }
    public var b: NodeRef { NodeRef(tile: bTile, index: bNode) }

    /// Values as seen when travelling the edge (FORMAT.md §10.2 table).
    @inline(__always) public func gain(reverse: Bool) -> Float { reverse ? loss : gain }
    @inline(__always) public func loss(reverse: Bool) -> Float { reverse ? gain : loss }
    @inline(__always) public func maxUp(reverse: Bool) -> UInt16 { reverse ? maxDownPermille : maxUpPermille }
    @inline(__always) public func maxDown(reverse: Bool) -> UInt16 { reverse ? maxUpPermille : maxDownPermille }
}

/// EDGE.flags (FORMAT.md §9.2).
public struct EdgeFlags: OptionSet, Sendable, Hashable {
    public let rawValue: UInt16
    public init(rawValue: UInt16) { self.rawValue = rawValue }
    public static let noElevation = EdgeFlags(rawValue: 1 << 0)
    public static let partialElevation = EdgeFlags(rawValue: 1 << 1)
    public static let crossesTile = EdgeFlags(rawValue: 1 << 2)
    public static let splitPart = EdgeFlags(rawValue: 1 << 3)
}

/// NFLG low byte (FORMAT.md §9.1).
public struct NodeFlags: OptionSet, Sendable, Hashable {
    public let rawValue: UInt8
    public init(rawValue: UInt8) { self.rawValue = rawValue }
    public static let tileBoundary = NodeFlags(rawValue: 1 << 0)
    public static let ford = NodeFlags(rawValue: 1 << 1)
    public static let steppingStones = NodeFlags(rawValue: 1 << 2)
    public static let barrierBlocksFoot = NodeFlags(rawValue: 1 << 3)
    public static let mountainPass = NodeFlags(rawValue: 1 << 4)
    public static let noElevation = NodeFlags(rawValue: 1 << 5)
    public static let split = NodeFlags(rawValue: 1 << 6)
    public static let coverageCut = NodeFlags(rawValue: 1 << 7)
}

/// ATTR.flags byte (FORMAT.md §8, offset 11).
public struct WayFlags: OptionSet, Sendable, Hashable {
    public let rawValue: UInt8
    public init(rawValue: UInt8) { self.rawValue = rawValue }
    public static let bridge = WayFlags(rawValue: 1 << 0)
    public static let tunnel = WayFlags(rawValue: 1 << 1)
    public static let ford = WayFlags(rawValue: 1 << 2)
    /// `oneway:foot=yes`: only a→b.
    public static let onewayForward = WayFlags(rawValue: 1 << 3)
    /// `oneway:foot=-1`: only b→a.
    public static let onewayBackward = WayFlags(rawValue: 1 << 4)
    public static let informal = WayFlags(rawValue: 1 << 5)
    public static let area = WayFlags(rawValue: 1 << 6)
    public static let seasonal = WayFlags(rawValue: 1 << 7)
}

/// ATTR record (FORMAT.md §8). 0 = tag absent, 255 = present with an unlisted value.
public struct WayAttributes: Sendable, Hashable {
    public var highway: UInt8
    public var sacScale: UInt8
    public var trailVisibility: UInt8
    public var surface: UInt8
    public var tracktype: UInt8
    public var smoothness: UInt8
    public var foot: UInt8
    public var access: UInt8
    public var viaFerrataScale: UInt8
    public var hikingRoutes: UInt8
    public var incline: UInt8
    public var flags: WayFlags

    public init(highway: UInt8 = 0, sacScale: UInt8 = 0, trailVisibility: UInt8 = 0, surface: UInt8 = 0,
                tracktype: UInt8 = 0, smoothness: UInt8 = 0, foot: UInt8 = 0, access: UInt8 = 0,
                viaFerrataScale: UInt8 = 0, hikingRoutes: UInt8 = 0, incline: UInt8 = 0, flags: WayFlags = []) {
        self.highway = highway; self.sacScale = sacScale; self.trailVisibility = trailVisibility
        self.surface = surface; self.tracktype = tracktype; self.smoothness = smoothness
        self.foot = foot; self.access = access; self.viaFerrataScale = viaFerrataScale
        self.hikingRoutes = hikingRoutes; self.incline = incline; self.flags = flags
    }

    /// Member of any hiking/foot/walking route relation (bits 0…4).
    public var isHikingRoute: Bool { hikingRoutes & 0x1F != 0 }
    /// sac_scale 1…6 or nil (absent / unrecognised).
    public var sac: Int? { (1...6).contains(sacScale) ? Int(sacScale) : nil }

    public var highwayName: String? { Enums.name(Enums.highway, highway) }
    public var surfaceName: String? { Enums.name(Enums.surface, surface) }
    public var trailVisibilityName: String? { Enums.name(Enums.trailVisibility, trailVisibility) }
    public var sacScaleName: String? { sacScale == 0 ? nil : sacScale == 255 ? "other" : "T\(sacScale)" }
    public var tracktypeName: String? { tracktype == 0 ? nil : tracktype == 255 ? "other" : "grade\(tracktype)" }
}

/// Enumeration tables of FORMAT.md §8/§9 (codes → OSM values).
public enum Enums {
    static func name(_ table: [String], _ code: UInt8) -> String? {
        if code == 0 { return nil }
        let i = Int(code) - 1
        return i < table.count ? table[i] : "other"
    }

    public enum Highway {
        public static let path: UInt8 = 1, footway: UInt8 = 2, track: UInt8 = 3, steps: UInt8 = 4
        public static let bridleway: UInt8 = 5, pedestrian: UInt8 = 6, viaFerrata: UInt8 = 7, cycleway: UInt8 = 8
        public static let livingStreet: UInt8 = 9, residential: UInt8 = 10, unclassified: UInt8 = 11
        public static let service: UInt8 = 12, tertiary: UInt8 = 13, secondary: UInt8 = 14, primary: UInt8 = 15
        public static let tertiaryLink: UInt8 = 16, secondaryLink: UInt8 = 17, primaryLink: UInt8 = 18
        public static let road: UInt8 = 19, trunk: UInt8 = 20, trunkLink: UInt8 = 21
        public static let motorway: UInt8 = 22, motorwayLink: UInt8 = 23, corridor: UInt8 = 24, platform: UInt8 = 25
    }

    public enum Surface {
        public static let paved: UInt8 = 1, asphalt: UInt8 = 2, concrete: UInt8 = 3, pavingStones: UInt8 = 6
        public static let cobblestone: UInt8 = 8, unpaved: UInt8 = 12, compacted: UInt8 = 13
        public static let fineGravel: UInt8 = 14, gravel: UInt8 = 15, pebblestone: UInt8 = 16
        public static let dirt: UInt8 = 19, earth: UInt8 = 20, ground: UInt8 = 21, grass: UInt8 = 22
        public static let sand: UInt8 = 25
    }

    public enum Access {
        public static let yes: UInt8 = 1, designated: UInt8 = 2, permissive: UInt8 = 3
        public static let privateValue: UInt8 = 6, no: UInt8 = 7, useSidepath: UInt8 = 8
    }

    public static let highway = [
        "path", "footway", "track", "steps", "bridleway", "pedestrian", "via_ferrata", "cycleway",
        "living_street", "residential", "unclassified", "service", "tertiary", "secondary", "primary",
        "tertiary_link", "secondary_link", "primary_link", "road", "trunk", "trunk_link", "motorway",
        "motorway_link", "corridor", "platform",
    ]
    public static let trailVisibility = ["excellent", "good", "intermediate", "bad", "horrible", "no"]
    public static let surface = [
        "paved", "asphalt", "concrete", "concrete:plates", "concrete:lanes", "paving_stones", "sett",
        "cobblestone", "unhewn_cobblestone", "metal", "wood", "unpaved", "compacted", "fine_gravel", "gravel",
        "pebblestone", "rock", "stone", "dirt", "earth", "ground", "grass", "grass_paver", "mud", "sand",
        "scree", "ice", "snow", "woodchips", "clay", "artificial_turf", "tartan", "rubber", "bare_rock",
        "shingle", "boulders",
    ]
    public static let smoothness = ["excellent", "good", "intermediate", "bad", "very_bad", "horrible",
                                    "very_horrible", "impassable"]
    public static let access = ["yes", "designated", "permissive", "destination", "customers", "private", "no",
                                "use_sidepath", "discouraged", "permit", "official", "delivery",
                                "agricultural", "forestry"]
    public static let barrier = ["gate", "lift_gate", "stile", "kissing_gate", "turnstile", "cattle_grid",
                                 "swing_gate", "block", "bollard", "chain", "fence", "wall", "entrance",
                                 "cycle_barrier", "border_control", "toll_booth", "debris", "hampshire_gate",
                                 "sliding_gate", "full-height_turnstile", "log", "rope", "spikes"]
    public static let barrierFence: UInt8 = 11
    public static let barrierWall: UInt8 = 12

    public static func barrierName(_ code: UInt8) -> String? { name(barrier, code) }
}
