import Foundation

public struct RouteRequest: Sendable, Hashable {
    /// Start, optional intermediate points, finish (≥ 2).
    public var waypoints: [Coordinate]
    public var profile: RoutingProfile
    /// Max distance (m) from a waypoint to the nearest routable edge.
    public var snapRadius: Double

    public init(waypoints: [Coordinate], profile: RoutingProfile = .cordMountain, snapRadius: Double = 300) {
        self.waypoints = waypoints
        self.profile = profile
        self.snapRadius = snapRadius
    }

    public init(from: Coordinate, to: Coordinate, via: [Coordinate] = [], profile: RoutingProfile = .cordMountain,
                snapRadius: Double = 300) {
        self.init(waypoints: [from] + via + [to], profile: profile, snapRadius: snapRadius)
    }
}

/// Offline pedestrian router over CRDG tiles.
///
/// Thread-safe; any number of `route` calls may run concurrently (they share the tile cache only).
/// `route` is a nonisolated async function, so it runs on the global concurrent executor, never on the
/// main actor. Cancelling the calling Task stops the search promptly with `RoutingError.cancelled`.
public final class Router: Sendable {
    public let store: TileStore

    /// Radius of the fallback search used to report the distance to the nearest trail.
    public static let nearestTrailSearchRadius = 5000.0

    public init(provider: any TileProvider, cacheLimitBytes: Int = 256 << 20) {
        store = TileStore(provider: provider, byteLimit: cacheLimitBytes)
    }

    public init(store: TileStore) { self.store = store }

    public func route(_ request: RouteRequest) async throws -> Route {
        try Task.checkCancellation()
        return try routeSync(request)
    }

    /// Synchronous variant (for the CLI, benchmarks and tests). Honours Task cancellation when called
    /// from inside a Task.
    public func routeSync(_ request: RouteRequest) throws -> Route {
        let t0 = DispatchTime.now().uptimeNanoseconds
        guard request.waypoints.count >= 2 else { throw RoutingError.invalidRequest("need at least 2 waypoints") }
        guard request.snapRadius > 0, request.snapRadius.isFinite else {
            throw RoutingError.invalidRequest("snap radius must be > 0")
        }
        for (i, w) in request.waypoints.enumerated()
        where !(w.lat.isFinite && w.lon.isFinite && abs(w.lat) < 90 && abs(w.lon) <= 180) {
            throw RoutingError.invalidRequest("waypoint \(i) has invalid coordinates \(w)")
        }
        try request.profile.validate()
        let model = CostModel(profile: request.profile)
        let ctx = SearchContext(store: store, model: model)

        var endpoints: [Endpoint] = []
        for (i, w) in request.waypoints.enumerated() {
            endpoints.append(try attach(ctx: ctx, point: w, index: i, radius: request.snapRadius))
        }
        var legs: [LegResult] = []
        for i in 0..<(endpoints.count - 1) {
            guard let leg = try AStar.search(ctx: ctx, start: endpoints[i], goal: endpoints[i + 1]) else {
                if !ctx.missing.isEmpty { throw RoutingError.missingTiles(ctx.missing.sorted()) }
                throw RoutingError.noRoute(leg: i)
            }
            legs.append(leg)
        }
        let ms = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e6
        return RouteBuilder.build(ctx: ctx, legs: legs, endpoints: endpoints, inputs: request.waypoints,
                                  profile: request.profile, elapsedMs: ms)
    }

    /// Nearest routable edge for a point under a profile.
    public func snap(_ point: Coordinate, profile: RoutingProfile = .cordMountain, radius: Double = 300) async throws -> SnapResult {
        let ctx = SearchContext(store: store, model: CostModel(profile: profile))
        let ep = try attach(ctx: ctx, point: point, index: 0, radius: radius)
        let tile = ctx.slots[ep.slot].tile
        let j = min(Int(ep.pos.rounded(.down)), ep.geomCount - 2)
        return SnapResult(tile: tile.id, edge: ep.edge, segment: j, t: ep.pos - Double(j), distance: ep.snapDistance,
                          point: ep.point)
    }

    private func attach(ctx: SearchContext, point: Coordinate, index: Int, radius: Double) throws -> Endpoint {
        var missing = Set<TileID>()
        // Only edges usable in at least one direction under the profile.
        let accept: (CRDGTile, Int) -> Bool = { tile, e in
            guard let slot = try? ctx.slot(for: tile.id) else { return false }
            let c = slot.costs[tile.edgeAttrIndex(e)]
            return !c.forbidden && !(c.blockForward && c.blockBackward)
        }
        if let s = try Snapper.nearest(store: store, point: point, maxDistance: radius, missing: &missing, accept: accept),
           let slot = try ctx.slotIndex(s.tile.rawValue) {
            return Endpoint(ctx: ctx, slot: slot, snap: s)
        }
        if let home = TileID(point), missing.contains(home) {
            throw RoutingError.missingTiles(missing.sorted())
        }
        var ignore = Set<TileID>()
        let far = try Snapper.nearest(store: store, point: point, maxDistance: Self.nearestTrailSearchRadius,
                                      missing: &ignore, accept: accept)
        if far == nil && !missing.isEmpty { throw RoutingError.missingTiles(missing.sorted()) }
        throw RoutingError.pointTooFarFromTrail(index: index, radius: radius, nearestDistance: far?.distance)
    }
}
