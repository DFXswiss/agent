// swift-tools-version: 6.0
// The macOS menu bar app of agent.dfx.swiss (README.md). `scripts/menu_bar_app.py` builds it and makes the app bundle.

import PackageDescription

// The data layer uses Foundation alone, so it also compiles and runs its tests on Linux. Views and App need AppKit.
#if os(Linux)
let macOnly = ["Views", "App"]
let macOnlyTests = ["Mac"]
let app: [Target] = []
#else
let macOnly: [String] = []
let macOnlyTests: [String] = []
let app: [Target] = [.executableTarget(name: "DFXAgentMenu", dependencies: ["MenuBar"])]
#endif

let package = Package(
    name: "DFXAgentMenu",
    platforms: [.macOS(.v15)],
    targets: app + [
        .target(name: "MenuBar", exclude: macOnly),
        .testTarget(name: "MenuBarTests", dependencies: ["MenuBar"], exclude: macOnlyTests),
    ],
    swiftLanguageModes: [.v5]
)
