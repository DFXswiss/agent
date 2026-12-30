import MenuBar

// The program starts on the main thread, which the compiler does not know of code outside a function.
MainActor.assumeIsolated { MenuBarApp.run() }
