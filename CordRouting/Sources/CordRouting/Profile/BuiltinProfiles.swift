import Foundation

extension RoutingProfile {
    /// Faithful port of `hiking-mountain.brf` with its own defaults (consider_elevation = false,
    /// SAC_scale_limit = 3 as a soft penalty, …). All Cord extensions are neutral.
    /// Use it for comparison with BRouter.
    public static let hikingMountain = RoutingProfile(name: "hiking-mountain")

    /// The app default: the same BRouter logic with elevation costs and Cord extensions turned on.
    public static let cordMountain: RoutingProfile = {
        var p = RoutingProfile(name: "cord-mountain")
        p.considerElevation = true          // charge for climbing and descending (7 m per m above 3 %)
        p.sacScaleLimit = 4                 // T5/T6 get the 9000 soft penalty…
        p.sacScalePreferred = 2             // T2 is the normal mountain trail
        p.cord.maxSacScale = 4              // …and are forbidden outright by the hard limit
        p.cord.trailVisibilityPenalty = [0, 0, 0.1, 0.5, 1.0, 2.0]
        p.cord.fordWayCost = 300            // a ford costs like 300 m of extra walking
        p.cord.fordNodeCost = 300
        p.cord.steppingStonesNodeCost = 50
        p.cord.allowViaFerrata = false
        p.cord.respectOnewayFoot = true
        p.cord.informalPenalty = 0.1
        p.cord.seasonalPenalty = 0.2
        p.cord.steepPenalty = 0.5
        p.cord.steepThresholdPermille = 500 // 50 % over 60 m
        p.cord.blockFenceWall = true
        return p
    }()

    public static let builtins: [String: RoutingProfile] = [
        hikingMountain.name: hikingMountain,
        cordMountain.name: cordMountain,
    ]

    /// A built-in profile by name, or nil.
    public static func builtin(_ name: String) -> RoutingProfile? { builtins[name] }
}
