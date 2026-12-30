import SwiftUI

struct TasksPage: View {
    @ObservedObject var state: WindowState
    let model: TasksModel
    @FocusState private var searchFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text(verbatim: WindowPage.tasks.title).pageTitle()
                Spacer()
                GlassSegment(label: t(.whose), options: [(.mine, t(.whoseMine)), (.all, t(.whoseAll))],
                             selection: $state.filters.scope)
                    .frame(width: 220)
            }
            GlassSegment(label: t(.situation), options: zip(TaskSituation.allCases, model.segments).map { ($0, $1) },
                         selection: $state.filters.situation, monospacedDigits: true)
                .frame(maxWidth: 720)
            HStack(spacing: 8) {
                search
                GlassMenu(label: t(.urgencyLabel),
                          options: [("", t(.urgencyAny))] + TaskOrder.urgencies.map { ($0, urgencyName($0)) },
                          selection: $state.filters.urgency)
                    .frame(width: 176)
                GlassMenu(label: t(.order), options: TaskOrder.allCases.map { ($0, $0.label) },
                          selection: $state.filters.order)
                    .frame(width: 176)
            }
            list
        }
        .onChange(of: state.store.lists[state.filters.key]?.total) { state.search() }
        .onChange(of: state.store.lists[state.filters.key]?.rows.count) { state.search() }
    }

    private var search: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").foregroundStyle(Ink.sub)
            TextField(t(.search), text: $state.filters.text)
                .textFieldStyle(.plain)
                .focused($searchFocused)
            if !state.filters.text.isEmpty {
                Button { state.filters.text = "" } label: { Image(systemName: "xmark.circle.fill") }
                    .buttonStyle(.plain).accessibilityLabel(Text(verbatim: t(.searchClear)))
            }
        }
        .glassField()
        .overlay {
            if searchFocused { Capsule().strokeBorder(Ink.blue, lineWidth: 2).allowsHitTesting(false) }
        }
        .frame(minWidth: 140, maxWidth: .infinity)
    }

    private var list: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let loaded = model.loaded {
                HStack {
                    Text(verbatim: loaded)
                    Spacer()
                    Button { if let url = model.listURL { NSWorkspace.shared.open(url) } } label: {
                        Text(verbatim: t(.openPlatform))
                    }.buttonStyle(.link).disabled(model.listURL == nil)
                }
                .padding(.bottom, 8)
            }
            if let message = model.message {
                HStack {
                    Text(verbatim: message)
                    if model.retry {
                        Button { if model.remote { state.search() } else { state.load(force: true) } } label: {
                            Text(verbatim: t(.retry))
                        }.buttonStyle(GlassButtonStyle())
                    }
                }
                .padding(.vertical, 8)
            }
            if let shown = model.shown { Text(verbatim: shown).padding(.bottom, 8) }
            ForEach(Array(model.rows.enumerated()), id: \.offset) { _, row in
                Divider()
                entry(row)
            }
            if model.more {
                Button { state.taskPage.more() } label: { Text(verbatim: t(.more)) }
                    .buttonStyle(GlassButtonStyle()).padding(.top, 16)
            }
        }
        .font(.system(size: 12)).foregroundStyle(Ink.sub)
        .windowCard()
    }

    private func entry(_ row: TasksModel.Row) -> some View {
        Button { if let url = row.url { NSWorkspace.shared.open(url) } } label: {
            HStack(alignment: .firstTextBaseline, spacing: 16) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: row.title)
                        .font(.system(size: 14))
                        .foregroundStyle(Ink.text)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    if !row.details.isEmpty { Text(verbatim: row.details) }
                }
                Spacer(minLength: 0)
                Text(verbatim: row.age).fixedSize()
            }
            .padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(row.url == nil)
        .help(Text(verbatim: row.title))
    }
}
