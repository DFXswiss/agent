import SwiftUI

/// The content of the status item in the menu bar.
struct StatusView: View {
    let model: StatusModel

    var body: some View {
        HStack(spacing: 8) {
            HStack(spacing: 8) {
                if let free = model.free {
                    ZStack {
                        Circle().strokeBorder(.primary.opacity(0.35), lineWidth: 2)
                        Circle().inset(by: 1).trim(from: 0, to: CGFloat(free) / 100)
                            .stroke(.primary, lineWidth: 2).rotationEffect(.degrees(-90))
                    }
                    .frame(width: 13, height: 13)
                }
                Text(verbatim: model.text).font(.system(size: 13, weight: .medium)).monospacedDigit()
            }
            .opacity(model.offline ? 0.5 : 1)
            if let badge = model.badge { CountBadge(text: badge, offline: model.offline, size: 16) }
        }
        .padding(.horizontal, 8)
        .frame(height: 18)
        .fixedSize()
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: model.label))
    }
}

/// Lets every click through to the button of the status item.
final class StatusHost: NSHostingView<StatusView> {
    override func hitTest(_ point: NSPoint) -> NSView? { nil }
}
