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
                          options: [("", t(.urgencyAny))] + TaskQuery.urgencies.map { ($0, urgencyName($0)) },
                          selection: $state.filters.urgency)
                    .frame(width: 176)
            }
            if let message = model.message { status(message) }
            ForEach(model.sections, id: \.id) { section in list(section) }
        }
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

    private func status(_ message: String) -> some View {
        HStack {
            Text(verbatim: message)
            if model.retry {
                Button { state.showTasks() } label: { Text(verbatim: t(.reload)) }.buttonStyle(GlassButtonStyle())
            }
        }
        .font(.system(size: 12)).foregroundStyle(Ink.sub)
        .windowCard()
    }

    private func list(_ section: TasksModel.Section) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if let heading = section.heading {
                Text(verbatim: heading).cardTitle().foregroundStyle(Ink.text).padding(.bottom, 8)
            }
            HStack {
                if let total = section.total { Text(verbatim: total) }
                Spacer()
                Button { if let url = section.url { NSWorkspace.shared.open(url) } } label: {
                    Text(verbatim: t(.openPlatform))
                }.buttonStyle(.link).disabled(section.url == nil)
            }
            .padding(.bottom, 8)
            ForEach(Array(section.rows.enumerated()), id: \.offset) { _, row in
                Divider()
                entry(row)
            }
            if section.more {
                Button { state.store.moreTasks(section.id) } label: { Text(verbatim: t(.more)) }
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
