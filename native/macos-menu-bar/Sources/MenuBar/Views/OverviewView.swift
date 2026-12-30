import SwiftUI

struct OverviewView: View {
    let model: OverviewModel
    var solid = false
    var open: (WindowPage, TaskSituation) -> Void = { _, _ in }
    var retry: () -> Void = {}
    private let shape = RoundedRectangle(cornerRadius: 16, style: .circular)

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Logo(size: 16)
                Text(verbatim: AppInfo.name).font(.system(size: 13, weight: .semibold))
                Spacer(minLength: 8)
                Text(verbatim: model.readAt).foregroundStyle(Ink.sub).font(.system(size: 12))
                    .lineLimit(1).minimumScaleFactor(0.75)
            }
            .padding(.horizontal, 16).frame(height: 36)
            if model.unpaired {
                VStack(alignment: .leading, spacing: 8) {
                    Text(verbatim: t(.pairing))
                    Text(verbatim: t(.pairingCommand))
                }
                .textSelection(.enabled)
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .overviewCard()
            } else {
                VStack(spacing: 8) {
                    VStack(spacing: 0) {
                        headline
                        providers
                    }.overviewCard()
                    questions.overviewCard()
                    situations.overviewCard()
                    Button { open(.subscriptions, .answer) } label: {
                        Text(verbatim: t(.openWindow)).fontWeight(.semibold).foregroundStyle(.white)
                            .frame(maxWidth: .infinity).frame(height: 36)
                            .contentShape(Rectangle())
                    }.buttonStyle(PrimaryButtonStyle())
                }
            }
        }
        .padding(.horizontal, 8).padding(.bottom, 8)
        .frame(width: 360)
        .font(.system(size: 14))
        .foregroundStyle(Ink.text)
        .buttonStyle(.plain)
        .background(solid ? Ink.background : Color.white.opacity(0.5))
        .overlay(alignment: .top) { Color.white.opacity(0.7).frame(height: 1).padding(.horizontal, 16) }
        .overlay(shape.strokeBorder(Ink.text.opacity(0.14), lineWidth: 0.5))
        .clipShape(shape)
        .environment(\.colorScheme, .light)
    }

    private var headline: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 4) {
                Text(verbatim: t(.freeHeadline)).font(.system(size: 12)).foregroundStyle(Ink.sub)
                InfoButton(topic: t(.freeHeadline), text: t(.freeAbout))
                Spacer(minLength: 0)
            }
            .frame(height: 16)
            Text(verbatim: model.free).font(.system(size: 32, weight: .semibold)).monospacedDigit()
                .foregroundStyle(model.offline ? Ink.sub : Ink.text)
                .lineLimit(1).frame(height: 40)
            HStack(spacing: 8) {
                StatusIcon(status: model.urgencies == .unknown ? .unknown
                                 : (model.urgencies == .paused ? .paused : .running))
                Text(verbatim: model.status).lineLimit(1).minimumScaleFactor(0.75)
            }
            .frame(height: 20)
            if let text = model.runsAgain {
                Text(verbatim: text).font(.system(size: 12)).foregroundStyle(Ink.sub)
                    .lineLimit(2).frame(height: 32, alignment: .topLeading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16).padding(.top, 16)
    }

    private var providers: some View {
        VStack(spacing: 0) {
            ForEach(model.providers, id: \.id) { provider in
                HStack(spacing: 8) {
                    Text(verbatim: provider.name).lineLimit(1).minimumScaleFactor(0.8)
                        .frame(width: 80, alignment: .leading)
                    GeometryReader { proxy in
                        Capsule().fill(Ink.text.opacity(0.07)
                            .shadow(.inner(color: Ink.text.opacity(0.14), radius: 1, y: 1)))
                            .overlay(alignment: .leading) {
                                if let value = provider.free {
                                    Capsule().fill(Ink.blue).frame(width: proxy.size.width * CGFloat(value) / 100)
                                        .overlay(alignment: .top) { Color.white.opacity(0.3).frame(height: 1) }
                                        .clipShape(Capsule())
                                        .opacity(model.offline ? 0.45 : 1)
                                }
                            }
                    }
                    .frame(height: 8)
                    Text(verbatim: provider.text).monospacedDigit().fontWeight(.medium)
                        .lineLimit(1).minimumScaleFactor(0.8).frame(width: 88, alignment: .trailing)
                }
                .frame(height: 36)
                .accessibilityElement(children: .combine)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 8)
    }

    private var questions: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(verbatim: t(.waiting)).fontWeight(.semibold)
                Spacer()
                CountBadge(text: model.count, offline: model.offline)
            }
            .frame(height: 20).padding(.bottom, 8)
            if let text = model.listStatus {
                HStack {
                    Text(verbatim: text).foregroundStyle(Ink.sub)
                    if model.retry {
                        Button(action: retry) { Text(verbatim: t(.retry)) }.foregroundStyle(Ink.accentText)
                    }
                }
                .font(.system(size: 12)).frame(height: 20)
            }
            ForEach(Array(model.questions.enumerated()), id: \.offset) { _, question in
                Button {
                    if let url = question.url { NSWorkspace.shared.open(url) } else { open(.tasks, .answer) }
                } label: {
                    HStack(spacing: 16) {
                        Text(verbatim: question.title).lineLimit(1).truncationMode(.tail)
                        Spacer(minLength: 0)
                        Text(verbatim: question.age).font(.system(size: 12)).foregroundStyle(Ink.sub).fixedSize()
                    }
                    .actionRow()
                }
            }
            if let title = model.showAll {
                Button { open(.tasks, .answer) } label: {
                    HStack { Text(verbatim: title).foregroundStyle(Ink.accentText); Spacer() }.actionRow()
                }
            }
        }
        .padding(.horizontal, 16).padding(.top, 16).padding(.bottom, 8)
    }

    private var situations: some View {
        VStack(spacing: 0) {
            ForEach(model.rows, id: \.situation) { row in
                Button { open(.tasks, row.situation) } label: {
                    HStack {
                        Text(verbatim: row.situation.label)
                        Spacer()
                        Text(verbatim: row.count).foregroundStyle(Ink.sub).monospacedDigit()
                    }
                    .lineLimit(1).minimumScaleFactor(0.75).actionRow()
                }
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 8)
    }
}

struct StatusIcon: View {
    let status: SubscriptionsModel.Status

    var body: some View {
        switch status {
        case .running: Image(systemName: "checkmark.circle").foregroundStyle(Ink.success)
        case .paused: Image(systemName: "pause.circle").foregroundStyle(Ink.warning)
        case .unknown: Image(systemName: "nosign").foregroundStyle(Ink.sub)
        }
    }
}

private struct PrimaryButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        let dark = Color(hex: 0x175FDB)
        let top = configuration.isPressed ? dark : Ink.blue
        return configuration.label
            .background(LinearGradient(colors: [top, dark], startPoint: .top, endPoint: .bottom))
            .overlay(alignment: .top) {
                if !configuration.isPressed { Color.white.opacity(0.25).frame(height: 1) }
            }
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .shadow(color: Ink.text.opacity(configuration.isPressed ? 0 : 0.2), radius: 3, y: 1)
    }
}

private struct RowHighlight: ViewModifier {
    @ViewLocal private var hovered = false
    func body(content: Content) -> some View {
        content.frame(height: 36).padding(.horizontal, 8)
            .background(hovered ? Ink.sunken : .clear, in: RoundedRectangle(cornerRadius: 8))
            .contentShape(Rectangle()).onHover { hovered = $0 }.padding(.horizontal, -8)
    }
}

private extension View {
    func overviewCard() -> some View {
        let card = RoundedRectangle(cornerRadius: 8, style: .circular)
        return background(Color.white.opacity(0.88), in: card)
            .overlay(card.strokeBorder(Ink.text.opacity(0.08)))
            .raisedSurface()
    }

    func actionRow() -> some View { modifier(RowHighlight()) }
}
