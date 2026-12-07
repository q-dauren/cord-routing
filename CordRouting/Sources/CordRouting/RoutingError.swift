import Foundation

/// Errors thrown by the router. Each has a stable machine-readable `code` (used by `cord-route --json`).
public enum RoutingError: Error, Sendable, Equatable, CustomStringConvertible {
    /// No path between waypoint `leg` and `leg + 1` under the profile.
    case noRoute(leg: Int)
    /// Waypoint `index` has no routable edge within the snap radius. `nearestDistance` is the distance in metres
    /// to the nearest routable edge found within a wider search (5 km), or nil if there is none.
    case pointTooFarFromTrail(index: Int, radius: Double, nearestDistance: Double?)
    /// Tiles needed for this request are not available (not downloaded). Sorted, unique.
    case missingTiles([TileID])
    /// Tile/manifest format version this reader does not support.
    case unsupportedFormat(String, String)
    /// Tile failed integrity checks (FORMAT.md §17).
    case corruptTile(String, String)
    /// I/O error while opening a tile.
    case tileIO(String, String)
    /// Tiles from different builds mixed (FORMAT.md §10.4).
    case datasetMismatch(expected: UInt64, found: UInt64, tile: TileID)
    case badManifest(String)
    case invalidProfile(String)
    case invalidRequest(String)
    case cancelled

    public var code: String {
        switch self {
        case .noRoute: "no_route"
        case .pointTooFarFromTrail: "point_too_far"
        case .missingTiles: "missing_tiles"
        case .unsupportedFormat: "unsupported_format"
        case .corruptTile: "corrupt_tile"
        case .tileIO: "tile_io"
        case .datasetMismatch: "dataset_mismatch"
        case .badManifest: "bad_manifest"
        case .invalidProfile: "invalid_profile"
        case .invalidRequest: "invalid_request"
        case .cancelled: "cancelled"
        }
    }

    public var description: String {
        switch self {
        case .noRoute(let leg): "no route found for leg \(leg) (waypoint \(leg) → \(leg + 1))"
        case let .pointTooFarFromTrail(i, r, d):
            if let d { "waypoint \(i) is \(Int(d.rounded())) m from the nearest trail (snap radius \(Int(r)) m)" }
            else { "waypoint \(i): no trail within 5 km" }
        case .missingTiles(let t): "missing tiles: \(t.map(\.name).joined(separator: ", "))"
        case let .unsupportedFormat(f, why): "\(f): unsupported format (\(why))"
        case let .corruptTile(f, why): "\(f): corrupt tile (\(why))"
        case let .tileIO(f, why): "\(f): \(why)"
        case let .datasetMismatch(e, f, t):
            "tile \(t.name) has dataset_id \(String(format: "%016llx", f)), expected \(String(format: "%016llx", e))"
        case .badManifest(let s): "bad manifest.json: \(s)"
        case .invalidProfile(let s): "invalid profile: \(s)"
        case .invalidRequest(let s): "invalid request: \(s)"
        case .cancelled: "cancelled"
        }
    }
}
