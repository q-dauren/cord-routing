import Foundation
#if canImport(Darwin)
import Darwin
#endif

/// Owner of the raw bytes of one tile: either a read-only `mmap` of a `.crdg` file
/// (preferred, FORMAT.md §13/§16) or an 8-byte aligned heap copy.
final class TileBytes: @unchecked Sendable {
    let base: UnsafeRawPointer
    let count: Int
    let isMapped: Bool
    private let deallocate: () -> Void

    init(mappingFile url: URL) throws {
        let fd = open(url.path, O_RDONLY)
        guard fd >= 0 else { throw RoutingError.tileIO(url.lastPathComponent, String(cString: strerror(errno))) }
        defer { close(fd) }
        var st = stat()
        guard fstat(fd, &st) == 0 else { throw RoutingError.tileIO(url.lastPathComponent, "fstat failed") }
        let size = Int(st.st_size)
        if size == 0 {
            let p = UnsafeMutableRawPointer.allocate(byteCount: 8, alignment: 8)
            base = UnsafeRawPointer(p); count = 0; isMapped = false
            deallocate = { p.deallocate() }
            return
        }
        guard let p = mmap(nil, size, PROT_READ, MAP_PRIVATE, fd, 0), p != MAP_FAILED else {
            throw RoutingError.tileIO(url.lastPathComponent, "mmap failed: \(String(cString: strerror(errno)))")
        }
        base = UnsafeRawPointer(p); count = size; isMapped = true
        deallocate = { munmap(p, size) }
    }

    init(copying data: Data) {
        let n = data.count
        let p = UnsafeMutableRawPointer.allocate(byteCount: max(n, 8), alignment: 8)
        data.withUnsafeBytes { raw in
            if let src = raw.baseAddress, n > 0 { p.copyMemory(from: src, byteCount: n) }
        }
        base = UnsafeRawPointer(p); count = n; isMapped = false
        deallocate = { p.deallocate() }
    }

    deinit { deallocate() }
}

/// Header fields (FORMAT.md §4).
public struct TileHeader: Sendable, Hashable {
    public var versionMajor: UInt16
    public var versionMinor: UInt16
    public var headerSize: UInt32
    public var flags: UInt32
    public var tileID: TileID
    public var tileLon: Int16
    public var tileLat: Int16
    public var sectionCount: UInt16
    public var minLonE7: Int32, minLatE7: Int32, maxLonE7: Int32, maxLatE7: Int32
    public var osmTimestamp: Int64
    public var buildTimestamp: Int64
    public var datasetID: UInt64
    public var nodeCount: UInt32
    public var edgeCount: UInt32
    public var adjacencyCount: UInt32
    public var pointCount: UInt32
    public var attrCount: UInt32
    public var gridCols: UInt16
    public var gridRows: UInt16
    public var cellEntryCount: UInt32
    public var hysteresisCm: UInt16
    public var maxEdgeLengthM: UInt16
    public var fileSize: UInt64
    public var sectionTableOffset: UInt32
    public var sampleStepDm: UInt16
    public var gradeWindowDm: UInt16

    public var hasOSMIDs: Bool { flags & 1 != 0 }
    public var datasetIDString: String { String(format: "%016llx", datasetID) }
}

/// One section-table entry (FORMAT.md §5).
public struct SectionInfo: Sendable, Hashable {
    public var tag: String
    public var elementSize: UInt32
    public var offset: UInt64
    public var count: UInt64
}

/// A parsed, validated, memory-mapped CRDG tile. Immutable and thread-safe.
public final class CRDGTile: @unchecked Sendable {
    public static let supportedMajor: UInt16 = 1
    static let headerSize = 128
    static let elevationMissing: Int16 = -32768

    public let header: TileHeader
    public let sections: [SectionInfo]
    public var id: TileID { header.tileID }
    public var nodeCount: Int { Int(header.nodeCount) }
    public var edgeCount: Int { Int(header.edgeCount) }
    public var byteCount: Int { bytes.count }
    /// Elevation hysteresis threshold, metres (header `hysteresis_cm`).
    public var hysteresisM: Double { Double(header.hysteresisCm) / 100 }

    let bytes: TileBytes
    @usableFromInline let b: UnsafeRawPointer
    // Section byte offsets.
    @usableFromInline let oNLON: Int, oNLAT: Int, oNELE: Int, oNFLG: Int, oNADJ: Int, oADJE: Int
    @usableFromInline let oEDGE: Int, oPLON: Int, oPLAT: Int, oPELE: Int, oATTR: Int, oGRDO: Int, oGRDE: Int
    let oNOID: Int?, oEWAY: Int?

    /// Expected element size per known tag (FORMAT.md §6).
    static let knownSections: [String: Int] = [
        "NLON": 4, "NLAT": 4, "NELE": 2, "NFLG": 2, "NADJ": 4, "ADJE": 4, "NOID": 8, "EDGE": 40,
        "EWAY": 8, "PLON": 4, "PLAT": 4, "PELE": 2, "ATTR": 16, "GRDO": 4, "GRDE": 4,
    ]
    static let optionalSections: Set<String> = ["NOID", "EWAY"]

    public convenience init(contentsOf url: URL) throws {
        try self.init(bytes: TileBytes(mappingFile: url), name: url.lastPathComponent)
    }

    public convenience init(data: Data, name: String = "<data>") throws {
        try self.init(bytes: TileBytes(copying: data), name: name)
    }

    /// Parses and runs the cheap O(1) integrity checks of FORMAT.md §17.
    init(bytes: TileBytes, name: String) throws {
        self.bytes = bytes
        b = bytes.base
        let n = bytes.count
        let p = bytes.base
        func bad(_ why: String) -> RoutingError { .corruptTile(name, why) }
        guard n >= Self.headerSize else { throw bad("file shorter than 128-byte header") }
        func u8(_ o: Int) -> UInt8 { p.load(fromByteOffset: o, as: UInt8.self) }
        func u16(_ o: Int) -> UInt16 { UInt16(littleEndian: p.loadUnaligned(fromByteOffset: o, as: UInt16.self)) }
        func i16(_ o: Int) -> Int16 { Int16(littleEndian: p.loadUnaligned(fromByteOffset: o, as: Int16.self)) }
        func u32(_ o: Int) -> UInt32 { UInt32(littleEndian: p.loadUnaligned(fromByteOffset: o, as: UInt32.self)) }
        func i32(_ o: Int) -> Int32 { Int32(littleEndian: p.loadUnaligned(fromByteOffset: o, as: Int32.self)) }
        func u64(_ o: Int) -> UInt64 { UInt64(littleEndian: p.loadUnaligned(fromByteOffset: o, as: UInt64.self)) }
        func i64(_ o: Int) -> Int64 { Int64(littleEndian: p.loadUnaligned(fromByteOffset: o, as: Int64.self)) }

        guard u8(0) == 0x43, u8(1) == 0x52, u8(2) == 0x44, u8(3) == 0x47 else { throw bad("bad magic") }
        let major = u16(4), minor = u16(6)
        guard major == Self.supportedMajor else {
            throw RoutingError.unsupportedFormat(name, "version \(major).\(minor), reader supports \(Self.supportedMajor).x")
        }
        let h = TileHeader(
            versionMajor: major, versionMinor: minor, headerSize: u32(8), flags: u32(12),
            tileID: TileID(rawValue: u16(16)), tileLon: i16(18), tileLat: i16(20), sectionCount: u16(22),
            minLonE7: i32(24), minLatE7: i32(28), maxLonE7: i32(32), maxLatE7: i32(36),
            osmTimestamp: i64(40), buildTimestamp: i64(48), datasetID: u64(56),
            nodeCount: u32(64), edgeCount: u32(68), adjacencyCount: u32(72), pointCount: u32(76),
            attrCount: u32(80), gridCols: u16(84), gridRows: u16(86), cellEntryCount: u32(88),
            hysteresisCm: u16(92), maxEdgeLengthM: u16(94), fileSize: u64(96),
            sectionTableOffset: u32(104), sampleStepDm: u16(108), gradeWindowDm: u16(110))
        guard h.headerSize == 128 else { throw bad("header_size \(h.headerSize) != 128") }
        guard h.fileSize == UInt64(n) else { throw bad("file_size \(h.fileSize) != actual \(n)") }
        guard h.tileID.rawValue < 64800, h.tileID.tx == Int(h.tileLon), h.tileID.ty == Int(h.tileLat) else {
            throw bad("tile_id \(h.tileID.rawValue) inconsistent with tile_lon/lat")
        }
        guard Int64(h.minLonE7) == Int64(h.tileLon) * 10_000_000, Int64(h.minLatE7) == Int64(h.tileLat) * 10_000_000,
              Int64(h.maxLonE7) == Int64(h.minLonE7) + 10_000_000, Int64(h.maxLatE7) == Int64(h.minLatE7) + 10_000_000
        else { throw bad("tile bbox inconsistent with tile_lon/lat") }
        guard h.gridCols > 0, h.gridRows > 0 else { throw bad("empty index grid") }
        let tableEnd = Int(h.sectionTableOffset) + Int(h.sectionCount) * 24
        guard Int(h.sectionTableOffset) >= 128, tableEnd <= n else { throw bad("section table out of bounds") }

        let N = UInt64(h.nodeCount)
        let expectedCounts: [String: UInt64] = [
            "NLON": N, "NLAT": N, "NELE": N, "NFLG": N, "NADJ": N + 1, "ADJE": UInt64(h.adjacencyCount),
            "NOID": N, "EDGE": UInt64(h.edgeCount), "EWAY": UInt64(h.edgeCount),
            "PLON": UInt64(h.pointCount), "PLAT": UInt64(h.pointCount), "PELE": UInt64(h.pointCount),
            "ATTR": UInt64(h.attrCount), "GRDO": UInt64(h.gridCols) * UInt64(h.gridRows) + 1,
            "GRDE": UInt64(h.cellEntryCount),
        ]
        var infos: [SectionInfo] = []
        var off: [String: Int] = [:]
        for s in 0..<Int(h.sectionCount) {
            let q = Int(h.sectionTableOffset) + s * 24
            let tag = String(decoding: UnsafeRawBufferPointer(start: p + q, count: 4), as: UTF8.self)
            let info = SectionInfo(tag: tag, elementSize: u32(q + 4), offset: u64(q + 8), count: u64(q + 16))
            infos.append(info)
            guard info.offset % 8 == 0 else { throw bad("section \(tag) not 8-byte aligned") }
            let (size, ovf) = UInt64(info.elementSize).multipliedReportingOverflow(by: info.count)
            guard !ovf, info.offset <= UInt64(n), size <= UInt64(n) - info.offset else {
                throw bad("section \(tag) out of bounds")
            }
            guard let expectedSize = Self.knownSections[tag] else { continue } // unknown tag: skip (§5)
            guard Int(info.elementSize) == expectedSize else {
                throw bad("section \(tag): element size \(info.elementSize), expected \(expectedSize)")
            }
            guard info.count == expectedCounts[tag]! else {
                throw bad("section \(tag): \(info.count) elements, header says \(expectedCounts[tag]!)")
            }
            guard off[tag] == nil else { throw bad("duplicate section \(tag)") }
            off[tag] = Int(info.offset)
        }
        for tag in Self.knownSections.keys where off[tag] == nil && !Self.optionalSections.contains(tag) {
            throw bad("missing section \(tag)")
        }
        header = h
        sections = infos
        oNLON = off["NLON"]!; oNLAT = off["NLAT"]!; oNELE = off["NELE"]!; oNFLG = off["NFLG"]!
        oNADJ = off["NADJ"]!; oADJE = off["ADJE"]!; oEDGE = off["EDGE"]!; oPLON = off["PLON"]!
        oPLAT = off["PLAT"]!; oPELE = off["PELE"]!; oATTR = off["ATTR"]!; oGRDO = off["GRDO"]!
        oGRDE = off["GRDE"]!; oNOID = off["NOID"]; oEWAY = off["EWAY"]
        // Cheap boundary checks on CSR / grid ends.
        if h.nodeCount > 0 || h.adjacencyCount > 0 {
            guard adjStart(0) == 0, adjStart(Int(h.nodeCount)) == Int(h.adjacencyCount) else {
                throw bad("NADJ does not start at 0 / end at adjacency_count")
            }
        }
        guard gridOffset(Int(h.gridCols) * Int(h.gridRows)) == Int(h.cellEntryCount) else {
            throw bad("GRDO last offset != cell_entry_count")
        }
    }

    // MARK: Nodes (all sections start 8-aligned, so aligned loads are safe — FORMAT.md §3)

    @inline(__always) public func nodeLonE7(_ i: Int) -> Int32 { b.load(fromByteOffset: oNLON + i &* 4, as: Int32.self) }
    @inline(__always) public func nodeLatE7(_ i: Int) -> Int32 { b.load(fromByteOffset: oNLAT + i &* 4, as: Int32.self) }
    @inline(__always) public func nodeEleRaw(_ i: Int) -> Int16 { b.load(fromByteOffset: oNELE + i &* 2, as: Int16.self) }
    @inline(__always) public func nodeFlagsRaw(_ i: Int) -> UInt16 { b.load(fromByteOffset: oNFLG + i &* 2, as: UInt16.self) }
    @inline(__always) public func nodeFlags(_ i: Int) -> NodeFlags { NodeFlags(rawValue: UInt8(truncatingIfNeeded: nodeFlagsRaw(i))) }
    @inline(__always) public func nodeBarrier(_ i: Int) -> UInt8 { UInt8(truncatingIfNeeded: nodeFlagsRaw(i) >> 8) }
    @inline(__always) public func adjStart(_ i: Int) -> Int { Int(b.load(fromByteOffset: oNADJ + i &* 4, as: UInt32.self)) }
    @inline(__always) public func adjEntry(_ k: Int) -> UInt32 { b.load(fromByteOffset: oADJE + k &* 4, as: UInt32.self) }

    public func nodeCoordinate(_ i: Int) -> Coordinate {
        Coordinate(lon: Double(nodeLonE7(i)) / 1e7, lat: Double(nodeLatE7(i)) / 1e7)
    }
    /// Metres or nil (`-32768`).
    public func nodeElevation(_ i: Int) -> Double? {
        let v = nodeEleRaw(i)
        return v == Self.elevationMissing ? nil : Double(v) / 2
    }
    public func nodeOSMID(_ i: Int) -> UInt64? { oNOID.map { b.load(fromByteOffset: $0 + i * 8, as: UInt64.self) } }

    // MARK: Edges

    @inline(__always) func eo(_ e: Int) -> Int { oEDGE + e &* 40 }
    @inline(__always) public func edgeANode(_ e: Int) -> UInt32 { b.load(fromByteOffset: eo(e), as: UInt32.self) }
    @inline(__always) public func edgeBNode(_ e: Int) -> UInt32 { b.load(fromByteOffset: eo(e) + 4, as: UInt32.self) }
    @inline(__always) public func edgeATile(_ e: Int) -> UInt16 { b.load(fromByteOffset: eo(e) + 8, as: UInt16.self) }
    @inline(__always) public func edgeBTile(_ e: Int) -> UInt16 { b.load(fromByteOffset: eo(e) + 10, as: UInt16.self) }
    @inline(__always) public func edgeGeomStart(_ e: Int) -> Int { Int(b.load(fromByteOffset: eo(e) + 12, as: UInt32.self)) }
    @inline(__always) public func edgeGeomCount(_ e: Int) -> Int { Int(b.load(fromByteOffset: eo(e) + 16, as: UInt16.self)) }
    @inline(__always) public func edgeAttrIndex(_ e: Int) -> Int { Int(b.load(fromByteOffset: eo(e) + 18, as: UInt16.self)) }
    @inline(__always) public func edgeLength(_ e: Int) -> Float { b.load(fromByteOffset: eo(e) + 20, as: Float.self) }
    @inline(__always) public func edgeGain(_ e: Int) -> Float { b.load(fromByteOffset: eo(e) + 24, as: Float.self) }
    @inline(__always) public func edgeLoss(_ e: Int) -> Float { b.load(fromByteOffset: eo(e) + 28, as: Float.self) }
    @inline(__always) public func edgeMaxUp(_ e: Int) -> UInt16 { b.load(fromByteOffset: eo(e) + 32, as: UInt16.self) }
    @inline(__always) public func edgeMaxDown(_ e: Int) -> UInt16 { b.load(fromByteOffset: eo(e) + 34, as: UInt16.self) }
    @inline(__always) public func edgeFlagsRaw(_ e: Int) -> UInt16 { b.load(fromByteOffset: eo(e) + 36, as: UInt16.self) }

    public func edge(_ e: Int) -> EdgeRecord {
        EdgeRecord(aNode: edgeANode(e), bNode: edgeBNode(e), aTile: TileID(rawValue: edgeATile(e)),
                   bTile: TileID(rawValue: edgeBTile(e)), geomStart: UInt32(edgeGeomStart(e)),
                   geomCount: UInt16(edgeGeomCount(e)), attrIndex: UInt16(edgeAttrIndex(e)),
                   length: edgeLength(e), gain: edgeGain(e), loss: edgeLoss(e), maxUpPermille: edgeMaxUp(e),
                   maxDownPermille: edgeMaxDown(e), flags: EdgeFlags(rawValue: edgeFlagsRaw(e)))
    }
    public func edgeWayID(_ e: Int) -> UInt64? { oEWAY.map { b.load(fromByteOffset: $0 + e * 8, as: UInt64.self) } }

    // MARK: Geometry

    @inline(__always) public func pointLonE7(_ i: Int) -> Int32 { b.load(fromByteOffset: oPLON + i &* 4, as: Int32.self) }
    @inline(__always) public func pointLatE7(_ i: Int) -> Int32 { b.load(fromByteOffset: oPLAT + i &* 4, as: Int32.self) }
    @inline(__always) public func pointEleRaw(_ i: Int) -> Int16 { b.load(fromByteOffset: oPELE + i &* 2, as: Int16.self) }
    public func pointElevation(_ i: Int) -> Double? {
        let v = pointEleRaw(i)
        return v == Self.elevationMissing ? nil : Double(v) / 2
    }
    public func pointCoordinate(_ i: Int) -> Coordinate {
        Coordinate(lon: Double(pointLonE7(i)) / 1e7, lat: Double(pointLatE7(i)) / 1e7)
    }

    // MARK: Attributes

    public var attrCount: Int { Int(header.attrCount) }
    public func attributes(_ k: Int) -> WayAttributes {
        let o = oATTR + k * 16
        func a(_ i: Int) -> UInt8 { b.load(fromByteOffset: o + i, as: UInt8.self) }
        return WayAttributes(highway: a(0), sacScale: a(1), trailVisibility: a(2), surface: a(3), tracktype: a(4),
                             smoothness: a(5), foot: a(6), access: a(7), viaFerrataScale: a(8), hikingRoutes: a(9),
                             incline: a(10), flags: WayFlags(rawValue: a(11)))
    }

    // MARK: Grid index (FORMAT.md §12)

    @inline(__always) func gridOffset(_ k: Int) -> Int { Int(b.load(fromByteOffset: oGRDO + k &* 4, as: UInt32.self)) }
    @inline(__always) func gridEntry(_ k: Int) -> Int { Int(b.load(fromByteOffset: oGRDE + k &* 4, as: UInt32.self)) }

    /// Cell (col, row) of a point, 64-bit integer arithmetic, clamped.
    public func cell(lonE7: Int32, latE7: Int32) -> (col: Int, row: Int) {
        let h = header
        // floor division (Swift "/" truncates toward zero; matters only for points outside the tile)
        func fdiv(_ a: Int64, _ d: Int64) -> Int64 { let q = a / d; return (a % d != 0 && a < 0) ? q - 1 : q }
        let c = fdiv((Int64(lonE7) - Int64(h.minLonE7)) * Int64(h.gridCols), Int64(h.maxLonE7) - Int64(h.minLonE7))
        let r = fdiv((Int64(latE7) - Int64(h.minLatE7)) * Int64(h.gridRows), Int64(h.maxLatE7) - Int64(h.minLatE7))
        return (Int(min(max(c, 0), Int64(h.gridCols) - 1)), Int(min(max(r, 0), Int64(h.gridRows) - 1)))
    }

    /// Edge indices registered in cell (col, row).
    public func cellEdges(col: Int, row: Int) -> [Int] {
        let k = row * Int(header.gridCols) + col
        return (gridOffset(k)..<gridOffset(k + 1)).map(gridEntry)
    }

    // MARK: Full validation (FORMAT.md §17, for tests and `cord-route info`)

    /// Returns a list of problems (empty = OK). O(N + E + P).
    public func validate() -> [String] {
        var p: [String] = []
        let h = header, n = nodeCount, ne = edgeCount, tid = h.tileID.rawValue
        var prev = 0
        for i in 0...n {
            let v = adjStart(i)
            if v < prev { p.append("NADJ not monotonic at \(i)"); break }
            prev = v
        }
        for k in 0..<Int(h.adjacencyCount) where Int(adjEntry(k) >> 1) >= ne {
            p.append("ADJE[\(k)] edge index out of range"); break
        }
        for e in 0..<ne {
            let at = edgeATile(e), bt = edgeBTile(e)
            if at != tid && bt != tid { p.append("edge \(e) has no endpoint in this tile"); break }
            if (at == tid && Int(edgeANode(e)) >= n) || (bt == tid && Int(edgeBNode(e)) >= n) {
                p.append("edge \(e): local node index out of range"); break
            }
            let s = edgeGeomStart(e), c = edgeGeomCount(e)
            if c < 2 || s + c > Int(h.pointCount) { p.append("edge \(e): bad geometry range"); break }
            if edgeAttrIndex(e) >= attrCount { p.append("edge \(e): attr_index out of range"); break }
            if at == tid {
                let a = Int(edgeANode(e))
                if pointLonE7(s) != nodeLonE7(a) || pointLatE7(s) != nodeLatE7(a) {
                    p.append("edge \(e): first geometry point != node a"); break
                }
            }
            if bt == tid {
                let bn = Int(edgeBNode(e))
                if pointLonE7(s + c - 1) != nodeLonE7(bn) || pointLatE7(s + c - 1) != nodeLatE7(bn) {
                    p.append("edge \(e): last geometry point != node b"); break
                }
            }
        }
        for i in 0..<n {
            let lo = nodeLonE7(i), la = nodeLatE7(i)
            if lo < h.minLonE7 || lo >= h.maxLonE7 || la < h.minLatE7 || la >= h.maxLatE7 {
                p.append("node \(i) outside tile bbox"); break
            }
        }
        for k in 0..<Int(h.cellEntryCount) where gridEntry(k) >= ne {
            p.append("GRDE[\(k)] edge index out of range"); break
        }
        return p
    }
}
