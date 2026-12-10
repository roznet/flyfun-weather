//
//  DebriefSectionTests.swift
//  flyfun-weatherTests
//
//  The Debrief section (#1024): the report DTO decodes the shared fixture
//  (`app/fixtures/api/debrief-report.json`, built by the #1023 server), the
//  answers body is the server's shape, and the section view model sends taps
//  back without deciding anything itself.
//

import Testing
import Foundation
@testable import flyfun_weather

@MainActor @Suite struct DebriefSectionTests {

    private var report: DebriefReport { FixtureFiles.decode(DebriefReport.self, "debrief-report") }

    private func answered(_ r: DebriefReport, _ id: String, _ answer: String, avoided: Bool = false) -> DebriefReport {
        DebriefReport(flightId: r.flightId, status: r.status, message: r.message, cancelled: r.cancelled,
                      summary: r.summary, questions: r.questions.map { q in
                          guard q.id == id else { return q }
                          return DebriefReport.Question(
                              id: q.id, kind: q.kind, text: q.text, options: q.options, avoidable: q.avoidable,
                              answer: .init(answer: answer, avoided: avoided, note: nil, answeredAt: nil))
                      })
    }

    @Test func theSharedFixtureDecodes() {
        let r = report
        #expect(r.headline == "No radar along the route.")
        #expect(r.questions.map(\.kind) == ["icing", "cloud", "showers"])
        #expect(r.questions.first?.options.map(\.id) == ["none", "light", "moderate_plus", "not_in_cloud"])
        #expect(r.questions.map(\.avoidable) == [true, false, true])
        #expect(r.questions.allSatisfy { $0.answer == nil })
        #expect((r.summary?.lines.count ?? 0) == 5)
    }

    /// A field missing from the server costs that field, not the whole section
    /// (Android's DTO defaults the same fields).
    @Test func aReportMissingFieldsStillDecodes() throws {
        let json = #"{"status":"ok","summary":{"headline":"Smooth"},"questions":[{"id":"icing-1-2","answer":{"answer":"none"}}]}"#
        let r = try JSONDecoder.weatherBrief.decode(DebriefReport.self, from: Data(json.utf8))
        #expect(r.headline == "Smooth")
        #expect(r.summary?.lines.isEmpty == true)
        #expect(r.questions.first?.options.isEmpty == true)
        #expect(r.questions.first?.avoidable == false)
        #expect(r.questions.first?.answer?.avoided == false)
        let bare = try JSONDecoder.weatherBrief.decode(DebriefReport.self, from: Data(#"{"status":"not_recorded"}"#.utf8))
        #expect(bare.questions.isEmpty)
    }

    @Test func theAnswersBodyIsSnakeCaseAndAClearOmitsTheAnswer() throws {
        let body = DebriefAnswersRequest(answers: [
            .init(questionId: "icing-110-192", answer: "light", avoided: true),
            .init(questionId: "cloud-55-165", answer: nil, avoided: false),
        ])
        let json = try JSONSerialization.jsonObject(with: JSONEncoder.weatherBrief.encode(body)) as? [String: Any]
        let answers = try #require(json?["answers"] as? [[String: Any]])
        #expect(answers[0]["question_id"] as? String == "icing-110-192")
        #expect(answers[0]["answer"] as? String == "light")
        #expect(answers[0]["avoided"] as? Bool == true)
        #expect(answers[1]["answer"] == nil)
    }

    @Test func theDebriefRequestCarriesTheQuestionsForm() throws {
        let req = DebriefRequest(decision: "flown", reasons: [], outcomes: [:], note: nil, form: "questions")
        let json = try JSONSerialization.jsonObject(with: req.encoded()) as? [String: Any]
        #expect(json?["form"] as? String == "questions")
        let legacy = DebriefRequest(decision: "flown", reasons: [], outcomes: [:], note: nil)
        let legacyJson = try JSONSerialization.jsonObject(with: legacy.encoded()) as? [String: Any]
        #expect(legacyJson?["form"] == nil)
    }

    @Test func flownTapStoresTheQuestionsFormAndReloadsTheReport() async {
        let mock = MockBriefingRepository()
        mock.debriefReportResult = .success(report)
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: nil, taxonomy: .bundledBaseline,
                                         repository: mock, report: report)
        #expect(vm.decision == nil)
        await vm.choose(.flown)
        #expect(mock.upsertedDebriefs.map(\.decision) == ["flown"])
        #expect(mock.upsertedDebriefs.first?.form == "questions")
        #expect(mock.upsertedDebriefs.first?.outcomes.isEmpty == true)
        #expect(vm.decision == .flown)
    }

    // MARK: - Monitor only and the list's quick debrief (#1062)

    @Test func monitorOnlyStoresMonitoringWithNoReasons() async {
        let mock = MockBriefingRepository()
        mock.debriefReportResult = .success(report)
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: nil, taxonomy: .bundledBaseline,
                                         repository: mock, report: report)
        #expect(vm.offered == [.flown, .cancelled, .monitoring])
        await vm.choose(.monitoring)
        #expect(mock.upsertedDebriefs.map(\.decision) == ["monitoring"])
        #expect(mock.upsertedDebriefs.first?.reasons.isEmpty == true)
        #expect(mock.upsertedDebriefs.first?.form == "questions")
        #expect(vm.decision == .monitoring)
        #expect(vm.didSave)
    }

    @Test func quickDebriefOffersFlownOnlyOncePast() {
        #expect(DebriefSectionViewModel.Decision.offered(isPast: true) == [.flown, .cancelled, .monitoring])
        #expect(DebriefSectionViewModel.Decision.offered(isPast: false) == [.cancelled, .monitoring])
    }

    @Test func quickDebriefWithoutAReportSavesAReasonAndAsksForNoReport() async {
        let mock = MockBriefingRepository()  // debriefReport unstubbed: a call would fail
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: nil, taxonomy: .bundledBaseline,
                                         repository: mock, offered: DebriefSectionViewModel.Decision.offered(isPast: false))
        await vm.toggleReason("ICE")
        #expect(mock.upsertedDebriefs.last?.decision == "cancelled")
        #expect(mock.upsertedDebriefs.last?.reasons == ["ICE"])
        #expect(vm.errorMessage == nil)
        #expect(vm.report == nil)
    }

    @Test func anUnsavedNoteNeedsAStoredDecisionAndAChange() {
        let stored = DebriefResponse(flightId: "ZZ-flt", decision: "monitoring", reasons: [], outcomes: [:],
                                     note: "watching", form: "questions", createdAt: "2026-11-20T12:00:00Z",
                                     updatedAt: "2026-11-20T12:00:00Z")
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: stored, taxonomy: .bundledBaseline,
                                         repository: MockBriefingRepository())
        #expect(!vm.hasUnsavedNote)
        vm.note = " watching "
        #expect(!vm.hasUnsavedNote)
        vm.note = "watching only"
        #expect(vm.hasUnsavedNote)
        vm.note = ""
        #expect(vm.hasUnsavedNote)
        let none = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: nil, taxonomy: .bundledBaseline,
                                           repository: MockBriefingRepository())
        none.note = "typed"
        #expect(!none.hasUnsavedNote)
    }

    @Test func aNoteOnAnOldFormFlownDebriefKeepsItsOutcomes() async {
        let mock = MockBriefingRepository()
        let legacy = DebriefResponse(flightId: "ZZ-flt", decision: "flown", reasons: [], outcomes: ["ICE": "worse"],
                                     note: nil, form: "legacy", createdAt: "2026-11-20T12:00:00Z",
                                     updatedAt: "2026-11-20T12:00:00Z")
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: legacy, taxonomy: .bundledBaseline,
                                         repository: mock)
        vm.note = "bumpy"
        await vm.saveNote()
        #expect(mock.upsertedDebriefs.last?.form == "legacy")
        #expect(mock.upsertedDebriefs.last?.outcomes == ["ICE": "worse"])
        #expect(mock.upsertedDebriefs.last?.note == "bumpy")
    }

    @Test func anOptionTapAnswersAndASecondTapClears() async {
        let mock = MockBriefingRepository()
        let r = report
        let icing = r.questions[0]
        mock.debriefReportResult = .success(answered(r, icing.id, "light"))
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: nil, taxonomy: .bundledBaseline,
                                         repository: mock, report: r)
        await vm.setAvoided(icing, true)  // before an answer: local, nothing sent
        #expect(mock.savedDebriefAnswers.isEmpty)
        await vm.answer(icing, option: "light")
        #expect(mock.savedDebriefAnswers.first?.answers
                == [.init(questionId: icing.id, answer: "light", avoided: true)])
        // An answer reads as flown even before a debrief row is read.
        #expect(vm.decision == .flown)
        let stored = vm.questions[0]
        await vm.answer(stored, option: "light")
        #expect(mock.savedDebriefAnswers.last?.answers.first?.answer == nil)
    }

    @Test func cancelReasonsAreSentInTaxonomyOrder() async {
        let mock = MockBriefingRepository()
        mock.debriefReportResult = .success(report)
        let vm = DebriefSectionViewModel(flightId: "ZZ-flt", debrief: nil, taxonomy: .bundledBaseline,
                                         repository: mock, report: report)
        await vm.toggleReason("WIND")
        await vm.toggleReason("IMC")
        #expect(mock.upsertedDebriefs.last?.decision == "cancelled")
        #expect(mock.upsertedDebriefs.last?.reasons == ["IMC", "WIND"])
    }

    @Test func theListGlyphFollowsTheServerCount() {
        var flight = makeFlight(id: "ZZ-flt", departureTime: "2026-01-01T09:00:00Z")
        flight.section = "past"
        #expect(!flight.needsDebrief)
        flight.questionsOpen = 2
        #expect(flight.needsDebrief)
        var shared = makeFlight(id: "ZZ-shared", departureTime: "2026-01-01T09:00:00Z", role: .subscriber)
        shared.questionsOpen = 2
        #expect(!shared.needsDebrief)
    }
}
