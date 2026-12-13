import SwiftUI

/// Quick debrief from the flight list (#1062): flown / cancelled / monitor
/// only, the cancel reasons and the note, in a small sheet. Each tap saves,
/// like the briefing's Debrief section, whose pieces it reuses. Before
/// departure only cancelled and monitor only are offered. The report's
/// questions stay in the briefing: "Open debrief" goes there.
/// Web twin: `web/ts/components/quick-debrief.ts`.
struct QuickDebriefSheet: View {
    let flight: FlightResponse
    @State private var viewModel: DebriefSectionViewModel
    /// Open the briefing on its Debrief section (past flights).
    let onOpenBriefing: () -> Void
    /// Runs on dismiss, with whether anything was saved.
    let onClose: (Bool) -> Void
    @Environment(\.dismiss) private var dismiss
    @Environment(AppState.self) private var appState

    init(flight: FlightResponse, taxonomy: DebriefTaxonomy, repository: any BriefingRepository,
         onOpenBriefing: @escaping () -> Void, onClose: @escaping (Bool) -> Void) {
        self.flight = flight
        self.onOpenBriefing = onOpenBriefing
        self.onClose = onClose
        _viewModel = State(initialValue: DebriefSectionViewModel(
            flightId: flight.id, debrief: flight.debrief, taxonomy: taxonomy, repository: repository,
            offered: DebriefSectionViewModel.Decision.offered(isPast: flight.isPast)))
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: Theme.spacingM) {
                    if !flight.isPast {
                        Text("Not flying this one? Mark it now: no debrief reminder after the planned time.")
                            .font(.subheadline)
                            .foregroundStyle(Theme.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    DebriefDecisionRow(viewModel: viewModel)
                    switch viewModel.decision {
                    case .cancelled:
                        DebriefReasons(viewModel: viewModel)
                        DebriefNoteField(viewModel: viewModel)
                    case .monitoring:
                        DebriefMonitoringNote()
                        DebriefNoteField(viewModel: viewModel)
                    case .flown where flight.isPast:
                        DebriefNoteField(viewModel: viewModel)
                    default:
                        EmptyView()
                    }
                    if let error = viewModel.errorMessage {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(Theme.red)
                            .accessibilityIdentifier("debriefError")
                    }
                    if flight.isPast {
                        Button {
                            dismiss()
                            onOpenBriefing()
                        } label: {
                            Label(openTitle, systemImage: "arrow.forward.square")
                                .font(.subheadline.weight(.medium))
                        }
                        .accessibilityIdentifier("quickDebriefOpenBriefing")
                    }
                }
                .disabled(viewModel.isBusy)
                .opacity(viewModel.isBusy ? 0.6 : 1)
                .padding(Theme.cardPadding)
            }
            .navigationTitle(flight.isPast ? "Debrief" : "Not flying?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        Task {
                            // A note typed but not saved goes in first; a
                            // failed save keeps the sheet open on its error.
                            if viewModel.hasUnsavedNote { await viewModel.saveNote() }
                            if viewModel.errorMessage == nil { dismiss() }
                        }
                    }
                        .accessibilityIdentifier("quickDebriefDone")
                }
            }
        }
        .presentationDetents([.medium, .large])
        // Swiping away would drop an unsaved note: Done saves it.
        .interactiveDismissDisabled(viewModel.hasUnsavedNote)
        .onDisappear {
            // A flight saved as flown: a moment the rating prompt may ask.
            if viewModel.didSave, viewModel.debrief?.decision == "flown" {
                appState.reviewPrompt.debriefedFlown()
            }
            onClose(viewModel.didSave)
        }
        .accessibilityIdentifier("quickDebriefSheet")
    }

    private var openTitle: String {
        let open = flight.openDebriefQuestions
        guard viewModel.decision == .flown, open > 0 else { return "Open debrief" }
        return open == 1 ? "1 question to answer in the briefing" : "\(open) questions to answer in the briefing"
    }
}
