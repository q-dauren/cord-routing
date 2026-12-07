import Foundation

/// Thread-safe tile cache with LRU eviction by byte size.
///
/// Mapped tiles cost address space and page cache rather than dirty memory, but the limit still bounds
/// what the router keeps open. A search holds strong references to the tiles it touched, so eviction
/// during a search never invalidates memory in use; the limit is then exceeded temporarily.
public final class TileStore: @unchecked Sendable {
    public let provider: any TileProvider
    public let byteLimit: Int

    private let lock = NSLock()
    private var cache: [TileID: (tile: CRDGTile, lastUse: UInt64)] = [:]
    private var clock: UInt64 = 0
    private var totalBytes = 0
    private var manifestLoaded = false
    private var manifestValue: Manifest?
    private var datasetID: UInt64?
    private var loads = 0

    public init(provider: any TileProvider, byteLimit: Int = 256 << 20) {
        self.provider = provider
        self.byteLimit = byteLimit
    }

    /// Manifest from the provider (loaded once). Fixes the expected `dataset_id`.
    public func manifest() throws -> Manifest? {
        lock.lock(); defer { lock.unlock() }
        return try manifestLocked()
    }

    private func manifestLocked() throws -> Manifest? {
        if !manifestLoaded {
            manifestValue = try provider.loadManifest()
            manifestLoaded = true
            if datasetID == nil { datasetID = manifestValue?.datasetIDValue }
        }
        return manifestValue
    }

    /// The tile, or nil if the provider does not have it.
    /// Throws on corrupt tiles, unsupported versions and `dataset_id` mismatch.
    public func tile(_ id: TileID) throws -> CRDGTile? {
        lock.lock(); defer { lock.unlock() }
        clock &+= 1
        if let hit = cache[id] {
            cache[id] = (hit.tile, clock)
            return hit.tile
        }
        _ = try manifestLocked()
        guard let src = try provider.source(for: id) else { return nil }
        let tile: CRDGTile
        switch src {
        case .file(let url): tile = try CRDGTile(contentsOf: url)
        case .data(let d): tile = try CRDGTile(data: d, name: id.fileName)
        }
        guard tile.id == id else { throw RoutingError.corruptTile(id.fileName, "header tile_id is \(tile.id.name)") }
        if let ds = datasetID, ds != tile.header.datasetID {
            throw RoutingError.datasetMismatch(expected: ds, found: tile.header.datasetID, tile: id)
        }
        datasetID = tile.header.datasetID
        loads += 1
        cache[id] = (tile, clock)
        totalBytes += tile.byteCount
        while totalBytes > byteLimit, cache.count > 1,
              let victim = cache.min(by: { $0.value.lastUse < $1.value.lastUse }), victim.key != id {
            cache[victim.key] = nil
            totalBytes -= victim.value.tile.byteCount
        }
        return tile
    }

    /// Whether a tile that the provider lacks would exist in the dataset (and so can be downloaded).
    /// Without a manifest every tile is assumed downloadable.
    public func isDownloadable(_ id: TileID) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard let m = try? manifestLocked() else { return true }
        return m.tile(id) != nil
    }

    /// Drops all cached tiles (e.g. after new tiles were downloaded).
    public func invalidate() {
        lock.lock(); defer { lock.unlock() }
        cache.removeAll()
        totalBytes = 0
        manifestLoaded = false
        manifestValue = nil
        datasetID = nil
    }

    public struct Stats: Sendable { public var cachedTiles: Int; public var cachedBytes: Int; public var loads: Int }
    public var stats: Stats {
        lock.lock(); defer { lock.unlock() }
        return Stats(cachedTiles: cache.count, cachedBytes: totalBytes, loads: loads)
    }
}
