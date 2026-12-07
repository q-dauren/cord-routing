import Foundation
import Testing
@testable import CordRouting

@Suite("CRDG format")
struct FormatTests {
    static func hex(_ s: String) -> [UInt8] {
        s.split(whereSeparator: { $0 == " " || $0 == "\n" }).map { UInt8($0, radix: 16)! }
    }

    /// Header bytes exactly as printed in FORMAT.md §15.
    static let headerHex = hex("""
    43 52 44 47 01 00 00 00 80 00 00 00 01 00 00 00
    08 bc 4c 00 2b 00 0f 00 00 ae 4c 2d 80 47 a1 19
    80 44 e5 2d 00 de 39 1a 00 00 00 00 00 00 00 00
    00 a5 18 6a 00 00 00 00 71 88 1d e6 a6 2b 0b fd
    05 00 00 00 05 00 00 00 09 00 00 00 0a 00 00 00
    02 00 00 00 20 00 20 00 05 00 00 00 f4 01 c8 00
    38 14 00 00 00 00 00 00 80 00 00 00 96 00 58 02
    00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
    """)
    /// EDGE record 2 at offset 0x2f0 (FORMAT.md §15).
    static let edge2Hex = hex("""
    02 00 00 00 00 00 00 00 08 bc 09 bc 04 00 00 00
    02 00 00 00 83 61 a2 43 14 00 a0 41 00 00 00 00
    3e 00 00 00 04 00 00 00
    """)

    var exampleURL: URL { Fixtures.formatExample.appendingPathComponent("E076_N43.crdg") }

    @Test("§15 example: fixture bytes equal the hex in FORMAT.md")
    func fixtureMatchesDocumentHex() throws {
        let d = try Data(contentsOf: exampleURL)
        #expect(d.count == 5176)
        #expect(Array(d.prefix(128)) == Self.headerHex)
        #expect(Array(d[752..<792]) == Self.edge2Hex)
        #expect(Array(d[128..<152]) == Self.hex("4e 4c 4f 4e 04 00 00 00 e8 01 00 00 00 00 00 00 05 00 00 00 00 00 00 00"))
    }

    @Test("§15 example: header fields")
    func header() throws {
        let t = try CRDGTile(contentsOf: exampleURL)
        let h = t.header
        #expect(h.versionMajor == 1 && h.versionMinor == 0 && h.headerSize == 128)
        #expect(h.hasOSMIDs)
        #expect(h.tileID.rawValue == 48136 && h.tileID.name == "E076_N43")
        #expect(h.tileLon == 76 && h.tileLat == 43 && h.sectionCount == 15)
        #expect(h.minLonE7 == 760_000_000 && h.minLatE7 == 430_000_000)
        #expect(h.maxLonE7 == 770_000_000 && h.maxLatE7 == 440_000_000)
        #expect(h.osmTimestamp == 0 && h.buildTimestamp == 1_780_000_000)
        #expect(h.datasetID == 0xfd0b_2ba6_e61d_8871 && h.datasetIDString == "fd0b2ba6e61d8871")
        #expect(h.nodeCount == 5 && h.edgeCount == 5 && h.adjacencyCount == 9 && h.pointCount == 10 && h.attrCount == 2)
        #expect(h.gridCols == 32 && h.gridRows == 32 && h.cellEntryCount == 5)
        #expect(h.hysteresisCm == 500 && h.maxEdgeLengthM == 200 && h.fileSize == 5176)
        #expect(h.sectionTableOffset == 128 && h.sampleStepDm == 150 && h.gradeWindowDm == 600)
    }

    @Test("§15 example: section table")
    func sectionTable() throws {
        let t = try CRDGTile(contentsOf: exampleURL)
        let expected: [(String, UInt32, UInt64, UInt64)] = [
            ("NLON", 4, 488, 5), ("NLAT", 4, 512, 5), ("NELE", 2, 536, 5), ("NFLG", 2, 552, 5), ("NADJ", 4, 568, 6),
            ("ADJE", 4, 592, 9), ("NOID", 8, 632, 5), ("EDGE", 40, 672, 5), ("EWAY", 8, 872, 5), ("PLON", 4, 912, 10),
            ("PLAT", 4, 952, 10), ("PELE", 2, 992, 10), ("ATTR", 16, 1016, 2), ("GRDO", 4, 1048, 1025),
            ("GRDE", 4, 5152, 5),
        ]
        #expect(t.sections.count == expected.count)
        for (s, e) in zip(t.sections, expected) {
            #expect(s.tag == e.0 && s.elementSize == e.1 && s.offset == e.2 && s.count == e.3)
        }
    }

    @Test("§15 example: node 2, its adjacency, edge 2 and ATTR[0]")
    func nodeEdgeAttr() throws {
        let t = try CRDGTile(contentsOf: exampleURL)
        #expect(t.nodeOSMID(2) == 3)
        #expect(t.nodeLonE7(2) == 769_980_000 && t.nodeLatE7(2) == 431_000_000)
        #expect(t.nodeEleRaw(2) == 3980 && t.nodeElevation(2) == 1990.0)
        #expect(t.nodeFlagsRaw(2) == 1 && t.nodeFlags(2) == .tileBoundary)
        #expect(t.adjStart(2) == 3 && t.adjStart(3) == 6)
        #expect((3..<6).map(t.adjEntry) == [3, 4, 6])

        let e = t.edge(2)
        #expect(e.aNode == 2 && e.bNode == 0)
        #expect(e.aTile.name == "E076_N43" && e.bTile.rawValue == 48137)
        #expect(e.geomStart == 4 && e.geomCount == 2 && e.attrIndex == 0)
        #expect(abs(e.length - 324.76) < 0.01)
        #expect(e.gain == Float(bitPattern: 0x41a0_0014) && e.loss == 0)
        #expect(e.maxUpPermille == 62 && e.maxDownPermille == 0 && e.flags == .crossesTile)
        #expect(t.edgeWayID(2) == 101)
        #expect(e.b == NodeRef(tile: TileID(rawValue: 48137), index: 0))
        // reverse direction swaps gain/loss and grades (§10.2)
        #expect(e.gain(reverse: true) == 0 && e.loss(reverse: true) == e.gain && e.maxUp(reverse: true) == 0)

        let a = t.attributes(0)
        #expect(a.highway == Enums.Highway.path && a.highwayName == "path")
        #expect(a.sacScale == 2 && a.trailVisibilityName == "good" && a.surface == 21 && a.surfaceName == "ground")
        #expect(a.hikingRoutes == 4 && a.isHikingRoute)
        #expect(t.validate().isEmpty)
    }

    @Test("§15 example: the cross-tile twin in E077_N43 points back with reverse=1")
    func crossTileTwin() throws {
        let t = try CRDGTile(contentsOf: Fixtures.formatExample.appendingPathComponent("E077_N43.crdg"))
        let entries = (t.adjStart(0)..<t.adjStart(1)).map(t.adjEntry)
        let twin = try #require(entries.first { $0 & 1 == 1 && t.edge(Int($0 >> 1)).aTile.rawValue == 48136 })
        let e = t.edge(Int(twin >> 1))
        #expect(e.aNode == 2 && e.bNode == 0 && e.geomCount == 2 && e.maxUpPermille == 62)
        #expect(t.nodeOSMID(0) == 4)
        #expect(t.validate().isEmpty)
    }

    @Test("mmap and in-memory loading give identical tiles; manifest matches")
    func loadingPaths() throws {
        let d = try Data(contentsOf: exampleURL)
        let a = try CRDGTile(contentsOf: exampleURL), b = try CRDGTile(data: d)
        #expect(a.header == b.header && a.edge(2) == b.edge(2))
        let m = try #require(try DirectoryTileProvider(directory: Fixtures.formatExample).loadManifest())
        #expect(m.datasetIDValue == a.header.datasetID)
        #expect(m.tile(a.id)?.size == 5176)
    }

    @Test("rejects other major versions, bad magic, wrong size, wrong element size, out-of-bounds section")
    func rejects() throws {
        let good = try Data(contentsOf: exampleURL)
        func mutate(_ f: (inout Data) -> Void) -> Data { var d = good; f(&d); return d }
        #expect(throws: RoutingError.self) { try CRDGTile(data: mutate { $0[4] = 2 }) }
        do {
            _ = try CRDGTile(data: mutate { $0[4] = 2 })
        } catch let e as RoutingError {
            #expect(e.code == "unsupported_format")
        }
        #expect(throws: RoutingError.self) { try CRDGTile(data: mutate { $0[0] = 0x58 }) }
        #expect(throws: RoutingError.self) { try CRDGTile(data: good.prefix(5000)) }
        #expect(throws: RoutingError.self) { try CRDGTile(data: good.prefix(100)) }
        // NLON element_size 4 → 8
        #expect(throws: RoutingError.self) { try CRDGTile(data: mutate { $0[128 + 4] = 8 }) }
        // NLON offset → huge
        #expect(throws: RoutingError.self) { try CRDGTile(data: mutate { $0[128 + 8 + 3] = 0x7f }) }
        // NLON offset not 8-aligned
        #expect(throws: RoutingError.self) { try CRDGTile(data: mutate { $0[128 + 8] = 0xe9 }) }
        // minor version bump and an unknown section tag are fine (§18)
        _ = try CRDGTile(data: mutate { $0[6] = 7 })
        _ = try CRDGTile(data: mutate { d in d.replaceSubrange(128 + 6 * 24 ..< 128 + 6 * 24 + 4, with: Array("XXXX".utf8)) })
    }

    @Test("tile ids: floor division, names, round trip")
    func tileIDs() {
        #expect(TileID(tx: 76, ty: 43)?.rawValue == 48136)
        #expect(TileID(tx: 77, ty: 43)?.rawValue == 48137)
        #expect(TileID(tx: -1, ty: -1)?.name == "W001_S01")
        #expect(TileID(name: "W001_S01") == TileID(tx: -1, ty: -1))
        #expect(TileID(name: "E076_N43")?.rawValue == 48136)
        #expect(TileID(lonE7: 770_000_000, latE7: 430_000_000)?.name == "E077_N43")   // lon 77.0 → tx 77
        #expect(TileID(lonE7: -1, latE7: -1)?.name == "W001_S01")                     // floor, not truncation
        #expect(TileID(lonE7: -10_000_000, latE7: 5)?.name == "W001_N00")
        let t = TileID(rawValue: 48136)
        #expect(t.tx == 76 && t.ty == 43)
    }

    @Test("synthetic writer output passes full validation")
    func synthValid() throws {
        var g = SynthGraph()
        let a = g.node(76.99, 43.10), b = g.node(77.01, 43.10), c = g.node(77.01, 43.12)
        g.edge(a, b); g.edge(b, c, via: [(77.012, 43.11, 1000)])
        for (_, d) in g.build() {
            let t = try CRDGTile(data: d)
            #expect(t.validate().isEmpty)
        }
    }
}
