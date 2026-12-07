import Foundation

/// Search state for one tile: the tile, its cost table under the profile, and dense per-node arrays
/// (allocated once when the search first touches the tile, reused across legs via generation stamps).
final class Slot {
    let tile: CRDGTile
    let costs: [CostEntry]
    let tileRaw: UInt16
    let n: Int
    let g: UnsafeMutablePointer<Double>
    let parent: UnsafeMutablePointer<UInt64>
    let parentAdj: UnsafeMutablePointer<UInt32>
    let stamp: UnsafeMutablePointer<UInt32>
    let closed: UnsafeMutablePointer<UInt32>

    init(tile: CRDGTile, model: CostModel) {
        self.tile = tile
        tileRaw = tile.id.rawValue
        costs = model.table(for: tile)
        n = max(tile.nodeCount, 1)
        g = .allocate(capacity: n)
        parent = .allocate(capacity: n)
        parentAdj = .allocate(capacity: n)
        stamp = .allocate(capacity: n); stamp.initialize(repeating: 0, count: n)
        closed = .allocate(capacity: n); closed.initialize(repeating: 0, count: n)
    }

    deinit {
        g.deallocate(); parent.deallocate(); parentAdj.deallocate(); stamp.deallocate(); closed.deallocate()
    }
}

/// Per-request state: tiles touched (pinned for the request's lifetime), missing tiles, search arrays.
/// Not thread-safe; one per `Router.route` call.
final class SearchContext {
    let store: TileStore
    let model: CostModel
    private(set) var slots: [Slot] = []
    private var slotByTile: [UInt16: Int] = [:]
    private var absent: Set<UInt16> = []
    /// Downloadable tiles that were needed but not available.
    var missing: Set<TileID> = []
    var heap = BinaryHeap()
    var generation: UInt32 = 0

    init(store: TileStore, model: CostModel) {
        self.store = store
        self.model = model
        heap.reserve(1 << 14)
    }

    /// Slot index for a tile, loading it on first use. nil if the tile is unavailable (recorded in `missing`).
    @inline(__always)
    func slotIndex(_ raw: UInt16) throws -> Int? {
        if let s = slotByTile[raw] { return s }
        return try loadSlot(raw)
    }

    private func loadSlot(_ raw: UInt16) throws -> Int? {
        if absent.contains(raw) { return nil }
        let id = TileID(rawValue: raw)
        guard let tile = try store.tile(id) else {
            absent.insert(raw)
            if store.isDownloadable(id) { missing.insert(id) }
            return nil
        }
        slots.append(Slot(tile: tile, model: model))
        slotByTile[raw] = slots.count - 1
        return slots.count - 1
    }

    func slot(for id: TileID) throws -> Slot? {
        try slotIndex(id.rawValue).map { slots[$0] }
    }

    func nextGeneration() {
        generation &+= 1
        if generation == 0 {               // wrapped: clear stamps
            for s in slots {
                s.stamp.update(repeating: 0, count: s.n)
                s.closed.update(repeating: 0, count: s.n)
            }
            generation = 1
        }
    }
}
