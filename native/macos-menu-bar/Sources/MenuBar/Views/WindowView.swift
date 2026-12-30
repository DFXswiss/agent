import SwiftUI

struct WindowView: View {
    @ObservedObject var state: WindowState
    @ObservedObject private var store: MenuBarStore

    init(state: WindowState) {
        self.state = state
        store = state.store
    }

    var body: some View {
        GeometryReader { geometry in
            let narrow = geometry.size.width < 860
            HStack(spacing: 0) {
                sidebar.frame(width: narrow ? 152 : 184)
                Ink.line.frame(width: 1)
                ScrollView(.vertical) {
                    page
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                        .padding(narrow ? 16 : 24)
                }
                .id(state.page)
                .background(Ink.background)
            }
        }
        .font(.system(size: 14))
        .foregroundStyle(Ink.text)
        .tint(Ink.blue)
        .environment(\.colorScheme, .light)
        .environment(\.locale, Reader.locale)
        .onChange(of: store.unpaired) { _, missing in
            if missing { store.hideList() } else { state.load() }
        }
    }

    @ViewBuilder var page: some View {
        if store.unpaired && state.page != .settings {
            VStack(alignment: .leading, spacing: 12) {
                Text(verbatim: t(.pairing)).fontWeight(.semibold)
                Text(verbatim: t(.pairingCommand)).textSelection(.enabled)
            }.windowCard()
        } else {
            switch state.page {
            case .subscriptions:
                SubscriptionsPage(state: state, summary: store.summary,
                                  model: SubscriptionsModel(store: store, provider: state.provider),
                                  people: PeopleModel(store.people[state.usagePeriod], period: state.usagePeriod))
            case .tasks:
                TasksPage(state: state, model: state.tasks)
            case .settings:
                SettingsPage(store: store, connection: state.connection)
            }
        }
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(WindowPage.allCases, id: \.self) { page in
                let selected = state.page == page
                Button { state.navigate(page) } label: {
                    HStack(spacing: 4) {
                        Text(verbatim: page.title).fontWeight(.medium)
                        Spacer(minLength: 0)
                        if page == .tasks, let count = store.status.badge {
                            CountBadge(text: count, offline: store.offline)
                        }
                    }
                    .padding(.horizontal, 8).frame(height: 36)
                    .foregroundStyle(selected ? Ink.accentText : Ink.sub)
                    .background(selected ? Ink.sunken : .clear, in: RoundedRectangle(cornerRadius: 8))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
            Spacer()
            Text(verbatim: state.readAt)
                .font(.system(size: 12)).foregroundStyle(Ink.sub)
                .padding(.horizontal, 8)
        }
        .padding(.vertical, 16).padding(.horizontal, 8)
        .background(Ink.surface)
    }
}
