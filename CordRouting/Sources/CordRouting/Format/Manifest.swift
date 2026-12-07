import Foundation

/// `manifest.json` (FORMAT.md §14). Unknown fields are ignored.
public struct Manifest: Sendable, Codable, Hashable {
    public struct Region: Sendable, Codable, Hashable {
        public var name: String
        public var title: String?
        /// [minLon, minLat, maxLon, maxLat]
        public var bbox: [Double]
    }

    public struct Compressed: Sendable, Codable, Hashable {
        public var file: String
        public var encoding: String
        public var size: Int
        public var sha256: String
    }

    public struct Tile: Sendable, Codable, Hashable {
        public var name: String
        public var tileID: UInt16
        public var lon: Int
        public var lat: Int
        public var file: String
        public var size: Int
        public var sha256: String
        public var compressed: Compressed?
        public var nodes: Int
        public var edges: Int

        enum CodingKeys: String, CodingKey {
            case name, tileID = "tile_id", lon, lat, file, size, sha256, compressed, nodes, edges
        }
        public var id: TileID { TileID(rawValue: tileID) }
    }

    public var format: String
    public var formatVersion: String
    public var generator: String?
    public var region: Region
    public var datasetID: String
    public var osmTimestamp: String?
    public var buildTimestamp: String?
    public var tiles: [Tile]

    enum CodingKeys: String, CodingKey {
        case format, formatVersion = "format_version", generator, region, datasetID = "dataset_id"
        case osmTimestamp = "osm_timestamp", buildTimestamp = "build_timestamp", tiles
    }

    /// `dataset_id` as the header's UInt64.
    public var datasetIDValue: UInt64? { UInt64(datasetID, radix: 16) }

    public func tile(_ id: TileID) -> Tile? { tiles.first { $0.tileID == id.rawValue } }

    /// Decodes and checks `format == "CRDG"` and the major version.
    public static func load(from data: Data) throws -> Manifest {
        let m: Manifest
        do { m = try JSONDecoder().decode(Manifest.self, from: data) } catch {
            throw RoutingError.badManifest("\(error)")
        }
        guard m.format == "CRDG" else { throw RoutingError.badManifest("format \(m.format) != CRDG") }
        let major = m.formatVersion.split(separator: ".").first.flatMap { UInt16($0) }
        guard major == CRDGTile.supportedMajor else {
            throw RoutingError.unsupportedFormat("manifest.json", "format_version \(m.formatVersion)")
        }
        guard m.datasetIDValue != nil else { throw RoutingError.badManifest("bad dataset_id \(m.datasetID)") }
        return m
    }
}
