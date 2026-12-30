import SwiftUI

enum GlassGeometry {
    static func nearestField(x: CGFloat, width: CGFloat, count: Int) -> Int {
        guard width > 4, count > 0 else { return 0 }
        let field = (width - 4) / CGFloat(count)
        return min(count - 1, Int(max(0, min(width, x) - 2) / field))
    }

    static func lensFrame(center: CGFloat, width: CGFloat, count: Int) -> CGRect {
        let lensWidth = min(width, (width - 4) / CGFloat(count) + 24)
        let x = min(max(0, center - lensWidth / 2), width - lensWidth)
        return CGRect(x: x, y: -7, width: lensWidth, height: 50)
    }

    static func pressScale(longerSide: CGFloat) -> CGFloat {
        min(1 + 16 / longerSide, 1.4)
    }
}

private struct Highlight: View {
    var body: some View {
        GeometryReader { proxy in
            let size = proxy.size
            EllipticalGradient(colors: [.white.opacity(0.35), .clear])
                .frame(width: size.width * 0.60, height: size.height * 0.68)
                .position(x: size.width * 0.21, y: size.height * 0.15)
        }
        .clipShape(Capsule())
    }
}

private struct GlassSurface: ViewModifier {
    var drop = false
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast

    func body(content: Content) -> some View {
        let opaque = drop && (reduceTransparency || contrast == .increased)
        content.background {
            ZStack {
                if drop {
                    Color.white
                } else {
                    LinearGradient(colors: [.white.opacity(0.94), .white.opacity(0.88)],
                                   startPoint: .top, endPoint: .bottom)
                }
            }
            .overlay { Highlight() }
            .overlay {
                Capsule().strokeBorder(.black.opacity(0.07), lineWidth: 1)
                    .blur(radius: 3).clipShape(Capsule())
                Capsule().strokeBorder(.white, lineWidth: 1).offset(y: 1)
                    .mask { LinearGradient(colors: [.white, .clear], startPoint: .top, endPoint: .center) }
                Capsule().strokeBorder(Ink.text.opacity(0.07), lineWidth: 1).offset(y: -1)
                    .mask { LinearGradient(colors: [.clear, .white], startPoint: .center, endPoint: .bottom) }
            }
            .clipShape(Capsule())
            .overlay {
                if opaque {
                    Capsule().strokeBorder(.black.opacity(0.20), lineWidth: 1)
                } else {
                    Capsule().strokeBorder(
                        LinearGradient(colors: [.black.opacity(0.08), .black.opacity(0.18)],
                                       startPoint: .top, endPoint: .bottom), lineWidth: 1)
                }
            }
            .shadow(color: drop ? .black.opacity(0.04) : Ink.text.opacity(0.06),
                    radius: drop ? 0.5 : 1, y: 1)
            .shadow(color: drop ? .black.opacity(0.12) : Ink.text.opacity(0.08),
                    radius: drop ? 4 : 8, y: drop ? 3 : 6)
        }
    }
}

private struct Lens: View {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        if reduceTransparency || contrast == .increased {
            Capsule().fill(.white).overlay(Capsule().strokeBorder(.black.opacity(0.20), lineWidth: 1))
        } else {
            glass
        }
    }

    // The SDK of older Command Line Tools does not know the glass of macOS 26.
    @ViewBuilder private var glass: some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            Color.clear.glassEffect(.clear, in: Capsule())
        } else {
            drawn
        }
        #else
        drawn
        #endif
    }

    private var drawn: some View {
        Capsule().fill(.white.opacity(0.12))
            .overlay(Capsule().strokeBorder(.black.opacity(0.16), lineWidth: 1))
            .overlay {
                Capsule().strokeBorder(.white.opacity(0.80), lineWidth: 1.5)
                    .mask {
                        VStack(spacing: 0) {
                            Color.white.frame(height: 1.5)
                            Spacer(minLength: 0)
                            Color.white.frame(height: 1.5)
                        }
                    }
            }
    }
}

private struct Knob: View {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        let opaque = reduceTransparency || contrast == .increased
        Circle().fill(.white)
            .overlay { Highlight() }
            .overlay {
                Circle().strokeBorder(.white.opacity(0.85), lineWidth: 1).offset(y: 1)
                Circle().strokeBorder(.white.opacity(0.70), lineWidth: 1).blur(radius: 3).offset(y: -1)
            }
            .clipShape(Circle())
            .overlay(Circle().strokeBorder(.black.opacity(opaque ? 0.20 : 0.24), lineWidth: 1))
            .shadow(color: .black.opacity(0.12), radius: 8, y: 6)
    }
}

// Keep the lens alive through travel and the short hold, even for an external selection.
private struct GlassIndicator: View {
    let index: Int
    let count: Int
    let width: CGFloat
    let pressed: Bool
    var pointer: CGFloat?
    var knob = false

    @Environment(\.isEnabled) private var enabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @ViewLocal private var traveling = false
    @ViewLocal private var settlement: Task<Void, Never>?

    var body: some View {
        let field = max(0, (width - 4) / CGFloat(count))
        let target = knob ? (index == 0 ? 16.0 : 36.0) : 2 + field * (CGFloat(index) + 0.5)
        let lifted = enabled && !reduceMotion && (pressed || traveling)
        let lens = knob ? CGRect(x: target - 18, y: 1, width: 36, height: 38)
                        : GlassGeometry.lensFrame(center: pointer ?? target, width: width, count: count)
        let restingWidth: CGFloat = knob ? 24 : field
        let restingHeight: CGFloat = knob ? 24 : 32
        ZStack {
            if knob {
                Knob().frame(width: 24, height: 24)
                    .opacity(lifted ? 0 : 1)
            } else {
                Color.clear.frame(width: field, height: 32)
                    .modifier(GlassSurface(drop: true))
                    .opacity(lifted ? 0 : 1)
            }
            if lifted {
                Lens().frame(width: lens.width, height: lens.height)
                    .transition(.opacity)
            }
        }
        .frame(width: lifted ? lens.width : restingWidth, height: lifted ? lens.height : restingHeight)
        .position(x: lifted ? lens.midX : target, y: knob ? 20 : 18)
        .id(reduceMotion ? index : 0)
        .transition(.opacity)
        .animation(reduceMotion ? .linear(duration: 0.09) : .spring(duration: 0.20, bounce: 0), value: index)
        .animation(reduceMotion ? nil : .spring(duration: 0.20, bounce: 0), value: pointer != nil)
        .onChange(of: index) { holdThroughTravel() }
        .onChange(of: pressed) { _, down in
            if down {
                settlement?.cancel()
                traveling = false
            } else {
                holdThroughTravel()
            }
        }
        .onDisappear {
            settlement?.cancel()
            traveling = false
        }
        .allowsHitTesting(false)
    }

    private func holdThroughTravel() {
        settlement?.cancel()
        guard enabled, !reduceMotion else {
            traveling = false
            return
        }
        traveling = true
        settlement = Task { @MainActor in
            do {
                try await Task.sleep(for: .milliseconds(280))
                withAnimation(.easeOut(duration: 0.25)) { traveling = false }
            } catch { return }
        }
    }
}

struct GlassToggleStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: {
            configuration.label
        }
        .buttonStyle(SwitchButton(isOn: configuration.isOn))
        .accessibilityRepresentation {
            Toggle(configuration).toggleStyle(.switch)
        }
    }

    private struct SwitchButton: ButtonStyle {
        let isOn: Bool
        @Environment(\.isEnabled) private var enabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion

        func makeBody(configuration: Configuration) -> some View {
            ZStack {
                Capsule().fill(isOn ? Ink.blue : Color(hex: 0x9AA5B8))
                    .frame(width: 52, height: 32)
                    .animation(.linear(duration: reduceMotion ? 0.09 : 0.20), value: isOn)
                GlassIndicator(index: isOn ? 1 : 0, count: 2, width: 52,
                                   pressed: configuration.isPressed, knob: true)
            }
            .frame(width: 52, height: 40)
            .contentShape(Rectangle())
            .opacity(enabled ? 1 : 0.4)
        }
    }
}

struct GlassSegment<Value: Hashable>: View {
    let label: String
    let options: [(value: Value, title: String)]
    @Binding var selection: Value
    var monospacedDigits = false

    @FocusState private var focused: Bool
    @GestureState private var press: DragGesture.Value?
    @Environment(\.isEnabled) private var enabled

    private var index: Int {
        options.firstIndex { $0.value == selection } ?? 0
    }

    var body: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            let field = max(0, (width - 4) / CGFloat(options.count))
            ZStack {
                Capsule().fill(Color(hex: 0x767680, opacity: 0.12))
                GlassIndicator(index: index, count: options.count, width: width,
                                   pressed: press != nil, pointer: dragPosition)
                HStack(spacing: 0) {
                    ForEach(options.indices, id: \.self) { i in
                        let font = Font.system(size: 14, weight: i == index ? .semibold : .regular)
                        Text(verbatim: options[i].title)
                            .font(monospacedDigits ? font.monospacedDigit() : font)
                            .foregroundStyle(Ink.text)
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                            .padding(.horizontal, 4)
                            .frame(width: field, height: 32)
                    }
                }
                .padding(.horizontal, 2)
            }
            .contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 0)
                .updating($press) { value, state, _ in state = value }
                .onEnded { value in
                    guard enabled else { return }
                    choose(GlassGeometry.nearestField(x: value.location.x, width: width, count: options.count))
                })
        }
        .frame(height: 36)
        .focusable(enabled)
        .focused($focused)
        .focusEffectDisabled()
        .overlay {
            if focused { Capsule().strokeBorder(Ink.blue, lineWidth: 2) }
        }
        .onKeyPress(.leftArrow) { choose(index - 1); return .handled }
        .onKeyPress(.rightArrow) { choose(index + 1); return .handled }
        .accessibilityRepresentation {
            Picker(label, selection: $selection) {
                ForEach(options, id: \.value) { option in
                    Text(verbatim: option.title).tag(option.value)
                }
            }.pickerStyle(.segmented).labelsHidden()
        }
    }

    private var dragPosition: CGFloat? {
        guard let press, abs(press.translation.width) > 2 else { return nil }
        return press.location.x
    }

    private func choose(_ i: Int) {
        guard enabled, options.indices.contains(i), i != index else { return }
        selection = options[i].value
    }
}

struct GlassMenu<Value: Hashable>: View {
    let label: String
    let options: [(value: Value, title: String)]
    @Binding var selection: Value

    private var picker: some View {
        Picker(label, selection: $selection) {
            ForEach(options, id: \.value) { option in
                Text(verbatim: option.title).tag(option.value)
            }
        }.labelsHidden()
    }

    var body: some View {
        Menu {
            picker.pickerStyle(.inline)
        } label: {
            HStack(spacing: 6) {
                Text(verbatim: options.first { $0.value == selection }?.title ?? "")
                    .lineLimit(1).minimumScaleFactor(0.85)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.up.chevron.down")
                    .font(.system(size: 11)).foregroundStyle(Ink.sub)
            }
            .font(.system(size: 14)).foregroundStyle(Ink.text)
            .glassField()
        }
        .menuIndicator(.hidden)
        .menuStyle(.button)
        .buttonStyle(.plain)
        .accessibilityRepresentation { picker.pickerStyle(.menu) }
    }
}

extension View {
    func glassField() -> some View {
        padding(.horizontal, 14)
            .frame(height: 36)
            .modifier(GlassSurface())
            .contentShape(Capsule())
    }
}

struct GlassButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        let pressed = configuration.isPressed
        let grow = pressed && !reduceMotion
        configuration.label
            .font(.system(size: 14, weight: .semibold)).foregroundStyle(Ink.text)
            .padding(.horizontal, 16).frame(height: 36)
            .modifier(GlassSurface())
            .contentShape(Capsule())
            .overlay(Capsule().fill(.white.opacity(pressed ? 0.28 : 0)))
            .visualEffect { content, proxy in
                let longerSide = max(proxy.size.width, proxy.size.height)
                return content.scaleEffect(grow ? GlassGeometry.pressScale(longerSide: longerSide) : 1)
            }
            .animation(.easeOut(duration: reduceMotion ? 0.09 : 0.20), value: pressed)
    }
}
