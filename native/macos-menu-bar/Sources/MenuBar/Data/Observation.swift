#if canImport(Combine)
@_exported import Combine
#else
// Combine exists on Apple systems alone. These two names let the store and its tests compile on Linux too.
protocol ObservableObject: AnyObject {}

@propertyWrapper
struct Published<Value> {
    var wrappedValue: Value
}
#endif
