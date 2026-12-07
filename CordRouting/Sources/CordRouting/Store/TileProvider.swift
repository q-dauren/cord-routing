import Foundation

/// Where the bytes of a tile come from.
public enum TileSource: Sendable {
    /// Uncompressed `.crdg` file on disk: memory-mapped (preferred).
    case file(URL)
    /// Bytes already in memory (e.g. just downloaded and inflated); copied into an aligned buffer.
    case data(Data)
}

/// Supplies tiles to the router. Implementations must be thread-safe.
///
/// A network-backed provider can be added later: return `nil` for tiles that are not downloaded yet,
/// the router then reports them in `RoutingError.missingTiles` so the app can offer a download.
public protocol TileProvider: Sendable {
    /// The tile's bytes, or nil when the tile is not available locally.
    func source(for tile: TileID) throws -> TileSource?
    /// The region manifest if available. Used to tell "tile is outside the dataset" from "not downloaded",
    /// and to check `dataset_id` (FORMAT.md §10.4).
    func loadManifest() throws -> Manifest?
}

/// Tiles in a directory: `<dir>/E076_N43.crdg` and optional `<dir>/manifest.json`.
public struct DirectoryTileProvider: TileProvider {
    public let directory: URL

    public init(directory: URL) { self.directory = directory }

    public func source(for tile: TileID) throws -> TileSource? {
        let url = directory.appendingPathComponent(tile.fileName)
        return FileManager.default.fileExists(atPath: url.path) ? .file(url) : nil
    }

    public func loadManifest() throws -> Manifest? {
        let url = directory.appendingPathComponent("manifest.json")
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try Manifest.load(from: Data(contentsOf: url))
    }

    /// Tile ids of all `.crdg` files present in the directory.
    public func availableTiles() -> [TileID] {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: directory.path)) ?? []
        return names.compactMap { n in
            n.hasSuffix(".crdg") ? TileID(name: String(n.dropLast(5))) : nil
        }.sorted()
    }
}

/// Tiles shipped inside an app bundle (resource folder).
public struct BundleTileProvider: TileProvider {
    private let inner: DirectoryTileProvider?

    /// - Parameter subdirectory: folder inside the bundle's resources, e.g. `"tiles"`.
    public init(bundle: Bundle = .main, subdirectory: String? = nil) {
        if let res = bundle.resourceURL {
            inner = DirectoryTileProvider(directory: subdirectory.map { res.appendingPathComponent($0) } ?? res)
        } else {
            inner = nil
        }
    }

    public func source(for tile: TileID) throws -> TileSource? { try inner?.source(for: tile) }
    public func loadManifest() throws -> Manifest? { try inner?.loadManifest() }
}

/// In-memory provider (tests, or tiles held by the app).
public struct InMemoryTileProvider: TileProvider {
    public var tiles: [TileID: Data]
    public var manifest: Manifest?
    public init(tiles: [TileID: Data], manifest: Manifest? = nil) {
        self.tiles = tiles
        self.manifest = manifest
    }
    public func source(for tile: TileID) throws -> TileSource? { tiles[tile].map(TileSource.data) }
    public func loadManifest() throws -> Manifest? { manifest }
}
