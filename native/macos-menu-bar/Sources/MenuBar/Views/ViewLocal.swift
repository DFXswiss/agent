import SwiftUI

/// SwiftUI's `State` under a name of our own: in the SDK of macOS 27 the attribute `State` is a macro whose plugin comes
/// only with Xcode, so the Command Line Tools alone could not build the app. The alias names the property wrapper.
typealias ViewLocal<Value> = SwiftUI.State<Value>
