// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "CordRouting",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [
        .library(name: "CordRouting", targets: ["CordRouting"]),
        .executable(name: "cord-route", targets: ["cord-route"]),
    ],
    targets: [
        .target(name: "CordRouting"),
        .executableTarget(name: "cord-route", dependencies: ["CordRouting"]),
        .testTarget(
            name: "CordRoutingTests",
            dependencies: ["CordRouting"],
            resources: [.copy("Fixtures")]
        ),
    ],
    swiftLanguageModes: [.v6]
)
