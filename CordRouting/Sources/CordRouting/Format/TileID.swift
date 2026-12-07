import Foundation

/// Geographic coordinate, WGS84 degrees. Order is (lon, lat) everywhere in this package,
/// like GeoJSON and BRouter's `lonlats`.
public struct Coordinate: Sendable, Hashable, Codable, CustomStringConvertible {
    public var lon: Double
    public var lat: Double
    public init(lon: Double, lat: Double) {
        self.lon = lon
        self.lat = lat
    }
    public var lonE7: Int32 { Int32((lon * 10_000_000).rounded()) }
    public var latE7: Int32 { Int32((lat * 10_000_000).rounded()) }
    public var description: String { String(format: "%.7f,%.7f", lon, lat) }
}

/// 1°×1° tile identifier (FORMAT.md §2): `tile_id = (ty + 90) * 360 + (tx + 180)`.
public struct TileID: Sendable, Hashable, Comparable, Codable, CustomStringConvertible {
    public let rawValue: UInt16

    public init(rawValue: UInt16) { self.rawValue = rawValue }

    /// - Parameters: tx, ty: south-west corner in whole degrees.
    public init?(tx: Int, ty: Int) {
        guard (-180...179).contains(tx), (-90...89).contains(ty) else { return nil }
        rawValue = UInt16((ty + 90) * 360 + (tx + 180))
    }

    /// Tile containing the point (floor division, also for negative coordinates).
    public init?(lonE7: Int32, latE7: Int32) {
        self.init(tx: Self.floorDiv(Int(lonE7), 10_000_000), ty: Self.floorDiv(Int(latE7), 10_000_000))
    }

    public init?(_ c: Coordinate) { self.init(lonE7: c.lonE7, latE7: c.latE7) }

    /// Parses names like `E076_N43`, `W001_S01`.
    public init?(name: String) {
        let u = Array(name.utf8)
        guard u.count == 8, u[4] == UInt8(ascii: "_"),
              let x = Int(String(decoding: u[1..<4], as: UTF8.self)),
              let y = Int(String(decoding: u[6..<8], as: UTF8.self)) else { return nil }
        let tx: Int, ty: Int
        switch u[0] { case UInt8(ascii: "E"): tx = x; case UInt8(ascii: "W"): tx = -x; default: return nil }
        switch u[5] { case UInt8(ascii: "N"): ty = y; case UInt8(ascii: "S"): ty = -y; default: return nil }
        self.init(tx: tx, ty: ty)
    }

    public var tx: Int { Int(rawValue) % 360 - 180 }
    public var ty: Int { Int(rawValue) / 360 - 90 }

    /// `E076_N43` (FORMAT.md §2).
    public var name: String {
        String(format: "%@%03d_%@%02d", tx >= 0 ? "E" : "W", abs(tx), ty >= 0 ? "N" : "S", abs(ty))
    }

    public var fileName: String { name + ".crdg" }
    public var description: String { name }

    public static func < (l: TileID, r: TileID) -> Bool { l.rawValue < r.rawValue }

    @inline(__always)
    static func floorDiv(_ a: Int, _ b: Int) -> Int {
        let q = a / b
        return (a % b != 0 && (a < 0) != (b < 0)) ? q - 1 : q
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        try c.encode(name)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let n = try? c.decode(UInt16.self) {
            self.init(rawValue: n)
        } else {
            let s = try c.decode(String.self)
            guard let t = TileID(name: s) else {
                throw DecodingError.dataCorruptedError(in: c, debugDescription: "bad tile name \(s)")
            }
            self = t
        }
    }
}

/// Global node reference (FORMAT.md §10.1).
public struct NodeRef: Sendable, Hashable {
    public var tile: TileID
    public var index: UInt32
    public init(tile: TileID, index: UInt32) {
        self.tile = tile
        self.index = index
    }
    public var key: UInt64 { UInt64(tile.rawValue) << 32 | UInt64(index) }
}
