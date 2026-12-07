import Foundation

enum Geo {
    /// Earth radius used by the pipeline for edge lengths (FORMAT.md §11).
    static let earthRadius = 6_371_008.8
    static let metersPerDegree = Double.pi * earthRadius / 180
    static let radPerDeg = Double.pi / 180

    /// Great-circle distance (haversine), metres. Same formula and radius as the pipeline, so the sum of
    /// segment distances along an edge equals its `length_m`, and the chord between two points never exceeds it.
    @inline(__always)
    static func distance(lon1: Double, lat1: Double, lon2: Double, lat2: Double) -> Double {
        let p1 = lat1 * radPerDeg, p2 = lat2 * radPerDeg
        let dp = p2 - p1, dl = (lon2 - lon1) * radPerDeg
        let s1 = sin(dp * 0.5), s2 = sin(dl * 0.5)
        let a = s1 * s1 + cos(p1) * cos(p2) * s2 * s2
        return 2 * earthRadius * asin(min(1, a.squareRoot()))
    }

    static func distance(_ a: Coordinate, _ b: Coordinate) -> Double {
        distance(lon1: a.lon, lat1: a.lat, lon2: b.lon, lat2: b.lat)
    }

    @inline(__always)
    static func distanceE7(_ lon1: Int32, _ lat1: Int32, _ lon2: Int32, _ lat2: Int32) -> Double {
        distance(lon1: Double(lon1) * 1e-7, lat1: Double(lat1) * 1e-7, lon2: Double(lon2) * 1e-7, lat2: Double(lat2) * 1e-7)
    }
}

/// Admissible distance-to-goal lower bound for A*: haversine with a precomputed cos(goal latitude).
struct GoalDistance {
    let lon: Double, lat: Double, cosLat: Double
    init(_ c: Coordinate) {
        lon = c.lon; lat = c.lat; cosLat = cos(c.lat * Geo.radPerDeg)
    }
    @inline(__always)
    func callAsFunction(lonE7: Int32, latE7: Int32) -> Double {
        let lo = Double(lonE7) * 1e-7, la = Double(latE7) * 1e-7
        let p1 = la * Geo.radPerDeg
        let s1 = sin((lat - la) * Geo.radPerDeg * 0.5), s2 = sin((lon - lo) * Geo.radPerDeg * 0.5)
        let a = s1 * s1 + cos(p1) * cosLat * s2 * s2
        return 2 * Geo.earthRadius * asin(min(1, a.squareRoot()))
    }
}
