import Foundation

/// A waypoint attached to an edge, with everything needed to build the virtual edges to its two ends
/// (the edge is split virtually at the projection point; FORMAT.md §12).
struct Endpoint {
    let slot: Int
    let edge: Int
    /// fractional geometry index in 0…geomCount-1
    let pos: Double
    /// share of the edge's geometric length between node a and the point (0…1)
    let frac: Double
    let point: Coordinate
    let snapDistance: Double
    let aRaw: UInt16, aIdx: UInt32, bRaw: UInt16, bIdx: UInt32
    let length: Double, gain: Double, loss: Double
    let maxUp: UInt16, maxDown: UInt16
    let entry: CostEntry
    let geomCount: Int

    init(ctx: SearchContext, slot: Int, snap: SnapResult) {
        let tile = ctx.slots[slot].tile
        let e = snap.edge
        self.slot = slot
        edge = e
        pos = snap.position
        point = snap.point
        snapDistance = snap.distance
        aRaw = tile.edgeATile(e); aIdx = tile.edgeANode(e)
        bRaw = tile.edgeBTile(e); bIdx = tile.edgeBNode(e)
        length = Double(tile.edgeLength(e)); gain = Double(tile.edgeGain(e)); loss = Double(tile.edgeLoss(e))
        maxUp = tile.edgeMaxUp(e); maxDown = tile.edgeMaxDown(e)
        entry = ctx.slots[slot].costs[tile.edgeAttrIndex(e)]
        geomCount = tile.edgeGeomCount(e)
        frac = Geometry.fraction(tile: tile, edge: e, position: snap.position)
    }

    /// Same physical edge (cross-tile edges have one record in each tile).
    func sameEdge(_ o: Endpoint) -> Bool {
        aRaw == o.aRaw && aIdx == o.aIdx && bRaw == o.bRaw && bIdx == o.bIdx && length == o.length
            && geomCount == o.geomCount && (slot == o.slot ? edge == o.edge : true)
    }

    /// Cost of walking along this edge between two fractions (f0 → f1); nil if not allowed.
    func partialCost(_ model: CostModel, from f0: Double, to f1: Double) -> Double? {
        if entry.forbidden { return nil }
        let d = abs(f1 - f0)
        if f1 >= f0 {
            if entry.blockForward { return nil }
            return model.edgeCost(entry, length: length * d, gain: gain * d, loss: loss * d, maxUp: maxUp, maxDown: maxDown)
        } else {
            if entry.blockBackward { return nil }
            return model.edgeCost(entry, length: length * d, gain: loss * d, loss: gain * d, maxUp: maxDown, maxDown: maxUp)
        }
    }
}

/// One walked piece of an edge: geometry positions `from` → `to` (fractional point indices, in the
/// EDGE record of tile slot `slot`). A full edge forward is `0 → n-1`, backward `n-1 → 0`.
struct Traversal {
    let slot: Int
    let edge: Int
    let from: Double
    let to: Double
    let cost: Double
    /// Real graph node reached at the end of this traversal (nil for the final virtual goal).
    let endSlot: Int?
    let endIdx: Int
}

struct LegResult {
    var traversals: [Traversal]
    var cost: Double
    var settled: Int
}

enum AStar {
    static let virtualSlot: UInt64 = 0xFFFF_FFFF
    static let startKey: UInt64 = virtualSlot << 32 | 0
    static let goalKey: UInt64 = virtualSlot << 32 | 1
    /// Safety margin for the heuristic: `length_m` is f32 and can be ~6e-8 shorter than the chord.
    static let heuristicScale = CostModel.minCostPerMeter * (1 - 1e-6)

    @inline(__always) static func key(_ slot: Int, _ idx: Int) -> UInt64 { UInt64(slot) << 32 | UInt64(idx) }

    /// A* from `start` to `goal`. Returns nil when no path exists.
    ///
    /// Heuristic: h(n) = haversine(n, goal) · 1.0 · (1 − 1e-6). Admissible because every edge costs at least
    /// its length (all costfactors ≥ 1, other terms ≥ 0) and an edge's length (haversine along its geometry)
    /// is never shorter than the great-circle distance between its ends; great-circle distance is a metric,
    /// so h is also consistent (monotone) and closed nodes never need reopening.
    static func search(ctx: SearchContext, start: Endpoint, goal: Endpoint) throws -> LegResult? {
        let model = ctx.model
        ctx.nextGeneration()
        let gen = ctx.generation
        ctx.heap.removeAll()
        let h = GoalDistance(goal.point)
        let hs = heuristicScale

        var goalG = Double.infinity
        var goalParent: UInt64 = 0
        var goalFromA = true

        var settled = 0

        // Relax a real node.
        @inline(__always) func relax(_ s: Int, _ i: Int, _ newG: Double, _ par: UInt64, _ adj: UInt32) {
            let sl = ctx.slots[s]
            if sl.stamp[i] != gen {
                sl.stamp[i] = gen
                sl.g[i] = .infinity
            } else if sl.closed[i] == gen {
                return
            }
            if newG < sl.g[i] {
                sl.g[i] = newG
                sl.parent[i] = par
                sl.parentAdj[i] = adj
                let t = sl.tile
                ctx.heap.push(newG + hs * h(lonE7: t.nodeLonE7(i), latE7: t.nodeLatE7(i)), key(s, i))
            }
        }

        func relaxGoal(_ newG: Double, _ par: UInt64, fromA: Bool) {
            if newG < goalG {
                goalG = newG; goalParent = par; goalFromA = fromA
                ctx.heap.push(newG, goalKey)
            }
        }

        // Start: virtual edges to both ends of the start edge (and straight to the goal if on the same edge).
        if let c = start.partialCost(model, from: start.frac, to: 0), let s = try ctx.slotIndex(start.aRaw) {
            let nc = model.nodeCost(flags: ctx.slots[s].tile.nodeFlagsRaw(Int(start.aIdx)), viaHikingRoute: start.entry.hikingRoute)
            relax(s, Int(start.aIdx), c + nc, startKey, 0)
        }
        if let c = start.partialCost(model, from: start.frac, to: 1), let s = try ctx.slotIndex(start.bRaw) {
            let nc = model.nodeCost(flags: ctx.slots[s].tile.nodeFlagsRaw(Int(start.bIdx)), viaHikingRoute: start.entry.hikingRoute)
            relax(s, Int(start.bIdx), c + nc, startKey, 1)
        }
        if start.sameEdge(goal), let c = start.partialCost(model, from: start.frac, to: goal.frac) {
            relaxGoal(c, startKey, fromA: true)
        }

        while let (f, k) = ctx.heap.pop() {
            if k == goalKey {
                if f > goalG { continue }
                break
            }
            let s = Int(k >> 32), i = Int(k & 0xFFFF_FFFF)
            let sl = ctx.slots[s]
            if sl.closed[i] == gen { continue }
            sl.closed[i] = gen
            settled += 1
            if settled & 1023 == 0 && Task.isCancelled { throw RoutingError.cancelled }
            let gu = sl.g[i]
            let tile = sl.tile
            let raw = sl.tileRaw

            // Goal edge endpoints.
            if raw == goal.aRaw && UInt32(i) == goal.aIdx, let c = goal.partialCost(model, from: 0, to: goal.frac) {
                relaxGoal(gu + c, k, fromA: true)
            }
            if raw == goal.bRaw && UInt32(i) == goal.bIdx, let c = goal.partialCost(model, from: 1, to: goal.frac) {
                relaxGoal(gu + c, k, fromA: false)
            }

            let costs = sl.costs
            let a0 = tile.adjStart(i), a1 = tile.adjStart(i + 1)
            var q = a0
            while q < a1 {
                let adj = tile.adjEntry(q)
                q += 1
                let e = Int(adj >> 1)
                let rev = adj & 1 == 1
                let ce = costs[tile.edgeAttrIndex(e)]
                if ce.forbidden || (rev ? ce.blockBackward : ce.blockForward) { continue }
                let tRaw = rev ? tile.edgeATile(e) : tile.edgeBTile(e)
                let tIdx = Int(rev ? tile.edgeANode(e) : tile.edgeBNode(e))
                let ts: Int
                if tRaw == raw {
                    ts = s
                } else {
                    guard let x = try ctx.slotIndex(tRaw) else { continue }   // missing tile: dead end
                    ts = x
                }
                let gain = Double(tile.edgeGain(e)), loss = Double(tile.edgeLoss(e))
                let mu = tile.edgeMaxUp(e), md = tile.edgeMaxDown(e)
                var c = rev
                    ? model.edgeCost(ce, length: Double(tile.edgeLength(e)), gain: loss, loss: gain, maxUp: md, maxDown: mu)
                    : model.edgeCost(ce, length: Double(tile.edgeLength(e)), gain: gain, loss: loss, maxUp: mu, maxDown: md)
                let tt = ts == s ? tile : ctx.slots[ts].tile
                c += model.nodeCost(flags: tt.nodeFlagsRaw(tIdx), viaHikingRoute: ce.hikingRoute)
                relax(ts, tIdx, gu + c, k, adj)
            }
        }

        guard goalG.isFinite else { return nil }

        // Reconstruct.
        var out: [Traversal] = []
        let gn = Double(goal.geomCount - 1)
        if goalParent == startKey {
            // same physical edge; cross-tile twin records share geometry (FORMAT.md §1), so positions agree
            out.append(Traversal(slot: start.slot, edge: start.edge, from: start.pos, to: goal.pos, cost: goalG,
                                 endSlot: nil, endIdx: 0))
        } else {
            let ps = Int(goalParent >> 32), pi = Int(goalParent & 0xFFFF_FFFF)
            out.append(Traversal(slot: goal.slot, edge: goal.edge, from: goalFromA ? 0 : gn, to: goal.pos,
                                 cost: goalG - ctx.slots[ps].g[pi], endSlot: nil, endIdx: 0))
            var cs = ps, ci = pi
            while true {
                let sl = ctx.slots[cs]
                let par = sl.parent[ci], adj = sl.parentAdj[ci]
                if par == startKey {
                    let sn = Double(start.geomCount - 1)
                    out.append(Traversal(slot: start.slot, edge: start.edge, from: start.pos, to: adj == 0 ? 0 : sn,
                                         cost: sl.g[ci], endSlot: cs, endIdx: ci))
                    break
                }
                let qs = Int(par >> 32), qi = Int(par & 0xFFFF_FFFF)
                let pt = ctx.slots[qs].tile
                let e = Int(adj >> 1), rev = adj & 1 == 1
                let n = Double(pt.edgeGeomCount(e) - 1)
                out.append(Traversal(slot: qs, edge: e, from: rev ? n : 0, to: rev ? 0 : n,
                                     cost: sl.g[ci] - ctx.slots[qs].g[qi], endSlot: cs, endIdx: ci))
                cs = qs; ci = qi
            }
        }
        out.reverse()
        return LegResult(traversals: out, cost: goalG, settled: settled)
    }
}

/// Geometry helpers on edges.
enum Geometry {
    /// Geometric (haversine) length share between the edge start and a fractional position.
    static func fraction(tile: CRDGTile, edge e: Int, position: Double) -> Double {
        let s = tile.edgeGeomStart(e), n = tile.edgeGeomCount(e)
        var total = 0.0, before = 0.0
        for j in 0..<(n - 1) {
            let d = Geo.distanceE7(tile.pointLonE7(s + j), tile.pointLatE7(s + j),
                                   tile.pointLonE7(s + j + 1), tile.pointLatE7(s + j + 1))
            if Double(j + 1) <= position { before += d } else if Double(j) < position { before += d * (position - Double(j)) }
            total += d
        }
        return total > 0 ? min(1, max(0, before / total)) : (position <= 0 ? 0 : 1)
    }
}
