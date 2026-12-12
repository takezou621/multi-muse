// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "multi-muse",
    platforms: [.macOS(.v14)],
    targets: [
        .target(name: "MultiMuseCore"),
        .executableTarget(name: "MultiMuse", dependencies: ["MultiMuseCore"]),
        .testTarget(name: "MultiMuseCoreTests", dependencies: ["MultiMuseCore"]),
        .testTarget(name: "MultiMuseWebKitTests", dependencies: ["MultiMuseCore"]),
    ]
)
