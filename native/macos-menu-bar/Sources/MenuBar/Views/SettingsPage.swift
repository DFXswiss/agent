import SwiftUI

struct SettingsPage: View {
    @ObservedObject var store: MenuBarStore
    let connection: String

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(verbatim: WindowPage.settings.title).pageTitle()
            VStack(alignment: .leading, spacing: 12) {
                Text(verbatim: t(.notifications)).fontWeight(.semibold)
                noticeSetting(.noticeQuestion, .noticeQuestionHint, \.questions)
                Divider()
                noticeSetting(.noticePausedSwitch, .noticePausedHint, \.paused)
                Divider()
                noticeSetting(.noticeResumed, .noticeResumedHint, \.resumed)
            }
            .windowCard()
            VStack(spacing: 16) {
                setting(t(.polling), t(.pollingHint)) {
                    GlassMenu(label: t(.polling),
                              options: MenuBarStore.pollingChoices.map { ($0, t(.pollingMinutes, ["n": String($0)])) },
                              selection: Binding(get: { store.pollingMinutes }, set: { store.setPollingMinutes($0) }))
                        .frame(width: 176)
                }
                Divider()
                setting(t(.connection), connection) {
                    if store.unpaired {
                        Text(verbatim: t(.pairingCommand)).font(.system(size: 12)).textSelection(.enabled)
                    }
                }
            }
            .windowCard()
        }
        .toggleStyle(GlassToggleStyle())
    }

    private func noticeSetting(_ title: TextKey, _ hint: TextKey,
                               _ key: WritableKeyPath<NoticeSettings, Bool>) -> some View {
        setting(t(title), t(hint)) {
            Toggle(isOn: Binding(get: { store.notices[keyPath: key] }, set: { enabled in
                var settings = store.notices
                settings[keyPath: key] = enabled
                store.setNotices(settings)
            })) { Text(verbatim: t(title)) }
                .labelsHidden().accessibilityLabel(Text(verbatim: t(title)))
        }
    }

    private func setting<Control: View>(_ title: String, _ detail: String,
                                        @ViewBuilder control: () -> Control) -> some View {
        HStack(spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: title).fontWeight(.medium)
                Text(verbatim: detail).font(.system(size: 12)).foregroundStyle(Ink.sub)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer()
            control()
        }
        .frame(minHeight: 40)
    }
}
