/// Min-heap of (priority, node key). Decrease-key is done by lazy deletion: stale entries are skipped
/// when popped (the node is already closed). Storage is reused between searches.
struct BinaryHeap {
    private(set) var keys: [Double] = []
    private(set) var vals: [UInt64] = []

    var isEmpty: Bool { keys.isEmpty }
    var count: Int { keys.count }

    mutating func removeAll() {
        keys.removeAll(keepingCapacity: true)
        vals.removeAll(keepingCapacity: true)
    }

    mutating func reserve(_ n: Int) {
        keys.reserveCapacity(n)
        vals.reserveCapacity(n)
    }

    @inline(__always)
    mutating func push(_ k: Double, _ v: UInt64) {
        var i = keys.count
        keys.append(k)
        vals.append(v)
        keys.withUnsafeMutableBufferPointer { K in
            vals.withUnsafeMutableBufferPointer { V in
                while i > 0 {
                    let p = (i - 1) >> 1
                    if K[p] <= k { break }
                    K[i] = K[p]; V[i] = V[p]
                    i = p
                }
                K[i] = k; V[i] = v
            }
        }
    }

    @inline(__always)
    mutating func pop() -> (Double, UInt64)? {
        guard let lastK = keys.popLast(), let lastV = vals.popLast() else { return nil }
        if keys.isEmpty { return (lastK, lastV) }
        let top = (keys[0], vals[0])
        let n = keys.count
        keys.withUnsafeMutableBufferPointer { K in
            vals.withUnsafeMutableBufferPointer { V in
                var i = 0
                while true {
                    let l = 2 * i + 1
                    if l >= n { break }
                    let r = l + 1
                    let c = (r < n && K[r] < K[l]) ? r : l
                    if K[c] >= lastK { break }
                    K[i] = K[c]; V[i] = V[c]
                    i = c
                }
                K[i] = lastK; V[i] = lastV
            }
        }
        return top
    }
}
