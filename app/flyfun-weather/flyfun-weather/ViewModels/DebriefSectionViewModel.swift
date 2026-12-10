import Foundation
import OSLog

/// Drives the **Debrief** section at the top of the Observed tab after the
/// live window (#1024). The server builds the report (#1023); this holds it,
/// sends the pilot's taps back, and swaps in what the server returns.
///
/// Reading order (web twin: `web/ts/components/debrief-section.ts`): the
/// headline, the flown / cancelled / monitor only tap, then either the
/// report's questions (one-tap options, the "I changed level or route"
/// toggle), the cancel reasons, or (monitor only, #1062) nothing but a short
/// note, and the report's detail lines folded.
///
/// The flight list's quick debrief (#1062, `QuickDebriefSheet`) drives the
/// same model with no report: it offers fewer decisions before departure and
/// never asks for the report.
///
/// Nothing is decided here: which questions are asked, their wording and the
/// options all come from the report. The only local state is a toggle ticked
/// before its question has an answer, and the note being typed.
@Observable
@MainActor
final class DebriefSectionViewModel {
    let flightId: String
    let taxonomy: DebriefTaxonomy
    private let repository: any BriefingRepository
    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "DebriefSection")

    private(set) var report: DebriefReport?
    private(set) var debrief: DebriefResponse?
    private(set) var isBusy = false
    private(set) var errorMessage: String?
    /// "I changed level or route" ticked before a chip was picked: sent with
    /// the answer.
    private(set) var pendingAvoided: [String: Bool] = [:]
    var note: String
    /// Something was saved since this model was made (the list reloads on
    /// closing the quick debrief).
    private(set) var didSave = false
    /// Called after each save with the stored debrief (the briefing card and
    /// the flight list re-sync from it).
    var onSaved: (@MainActor (DebriefResponse?) -> Void)?

    /// The decisions offered, in order (`Decision.offered(isPast:)`).
    let offered: [Decision]

    init(flightId: String, debrief: DebriefResponse?, taxonomy: DebriefTaxonomy,
         repository: any BriefingRepository, report: DebriefReport? = nil,
         offered: [Decision] = Decision.allCases) {
        self.flightId = flightId
        self.offered = offered
        self.debrief = debrief
        self.taxonomy = taxonomy
        self.repository = repository
        self.report = report
        self.note = debrief?.note ?? ""
    }

    enum Decision: String, CaseIterable {
        case flown, cancelled, monitoring

        /// The decisions the flight list's quick debrief offers (#1062): all
        /// three once the flight is past; before departure only cancelled and
        /// monitor only, which a pilot knows ahead.
        static func offered(isPast: Bool) -> [Decision] {
            isPast ? allCases : [.cancelled, .monitoring]
        }
    }

    /// The stored debrief's decision, else flown once any question has an
    /// answer (answering stores the flight as flown).
    var decision: Decision? {
        if let stored = debrief?.decision, let d = Decision(rawValue: stored) { return d }
        if report?.questions.contains(where: { $0.answer != nil }) == true { return .flown }
        return nil
    }

    var questions: [DebriefReport.Question] { report?.questions ?? [] }
    var detailLines: [DebriefReport.Line] { report?.summary?.lines ?? [] }
    var selectedReasons: Set<String> {
        debrief?.decision == "cancelled" ? Set(debrief?.reasons ?? []) : []
    }
    var noteTooLong: Bool { note.count > taxonomy.noteMaxLength }

    func isAvoided(_ question: DebriefReport.Question) -> Bool {
        question.answer?.avoided ?? pendingAvoided[question.id] ?? false
    }

    // MARK: - Load

    func load() async {
        do {
            report = try await repository.debriefReport(flightId: flightId)
        } catch {
            Self.logger.error("Debrief report failed for \(self.flightId): \(error)")
        }
    }

    // MARK: - Actions

    func choose(_ decision: Decision) async {
        guard decision != self.decision else { return }
        await saveDecision(decision, reasons: [])
    }

    /// Tap an option: answer it, or clear it when it is the stored answer.
    func answer(_ question: DebriefReport.Question, option: String) async {
        let clearing = question.answer?.answer == option
        await send(.init(questionId: question.id, answer: clearing ? nil : option,
                         avoided: isAvoided(question)))
    }

    func setAvoided(_ question: DebriefReport.Question, _ avoided: Bool) async {
        if let stored = question.answer {
            await send(.init(questionId: question.id, answer: stored.answer, avoided: avoided))
        } else {
            pendingAvoided[question.id] = avoided
        }
    }

    func toggleReason(_ tagId: String) async {
        var reasons = selectedReasons
        if reasons.contains(tagId) { reasons.remove(tagId) } else { reasons.insert(tagId) }
        await saveDecision(.cancelled, reasons: taxonomy.tags.map(\.id).filter { reasons.contains($0) })
    }

    /// The note as typed differs from the one stored with a decision. The
    /// list's quick debrief saves it on Done rather than drop it.
    var hasUnsavedNote: Bool {
        decision != nil && !noteTooLong && trimmedNote != debrief?.note
    }

    func saveNote() async {
        guard let decision, !noteTooLong else { return }
        await saveDecision(decision, reasons: decision == .cancelled ? Array(debrief?.reasons ?? []) : [])
    }

    // MARK: - Saving

    private var trimmedNote: String? {
        let t = note.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? nil : t
    }

    private func saveDecision(_ decision: Decision, reasons: [String]) async {
        guard !isBusy else { return }
        isBusy = true
        errorMessage = nil
        defer { isBusy = false }
        do {
            // A note on an old-form flown debrief keeps its graded outcomes:
            // the questions form would re-derive them from (absent) answers.
            let keepLegacy = decision == .flown && debrief?.decision == "flown" && debrief?.form == "legacy"
            let request = DebriefRequest(decision: decision.rawValue, reasons: reasons,
                                         outcomes: keepLegacy ? (debrief?.outcomes ?? [:]) : [:],
                                         note: noteTooLong ? debrief?.note : trimmedNote,
                                         form: keepLegacy ? "legacy" : "questions")
            let saved = try await repository.upsertDebrief(flightId: flightId, request: request)
            debrief = saved
            didSave = true
            onSaved?(saved)
        } catch {
            errorMessage = "Could not save. Check your connection and try again."
            Self.logger.error("Debrief save failed: \(error)")
            return
        }
        // The list's quick debrief has no report to refresh.
        guard report != nil else { return }
        // The report reads the decision: a cancelled flight asks nothing. The
        // decision is stored by now, so a failed refetch keeps the old report
        // instead of showing the save as failed.
        do {
            report = try await repository.debriefReport(flightId: flightId)
        } catch {
            Self.logger.error("Debrief report refetch failed: \(error)")
        }
    }

    private func send(_ item: DebriefAnswersRequest.Item) async {
        guard !isBusy else { return }
        isBusy = true
        errorMessage = nil
        defer { isBusy = false }
        do {
            report = try await repository.saveDebriefAnswers(
                flightId: flightId, request: DebriefAnswersRequest(answers: [item]))
            pendingAvoided[item.questionId] = nil
        } catch {
            errorMessage = "Could not save. Check your connection and try again."
            Self.logger.error("Debrief answer failed: \(error)")
            return
        }
        // The server folds the answers into the stored debrief: the first
        // answer stores the flight as flown, clearing the last one drops a
        // derived debrief with no note. Follow what it stored rather than guess.
        do {
            debrief = try await repository.fetchDebrief(flightId: flightId)
        } catch APIError.notFound {
            debrief = nil
        } catch {
            Self.logger.error("Debrief refetch failed: \(error)")
            if let d = debrief, d.decision != "flown" {
                debrief = DebriefResponse(flightId: d.flightId, decision: "flown", reasons: [], outcomes: d.outcomes,
                                          note: d.note, form: "questions", createdAt: d.createdAt,
                                          updatedAt: d.updatedAt)
            }
        }
        onSaved?(debrief)
    }
}
