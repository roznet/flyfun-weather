//
//  Atmos3DModelSwitchTests.swift
//  flyfun-weatherTests
//
//  #1096 — the 3D Synoptic view's ECMWF / ICON-EU switch: it keeps the valid time on screen and
//  takes the newest run of the other model with that step; with none it shows the chooser's
//  message, draws nothing under it, and switching back restores the scene. Mirrors the Android
//  `Atmos3DModelSwitchTest.kt`.
//

import Foundation
import Testing
@testable import flyfun_weather

@MainActor
@Suite("Atmos3DModelSwitch")
struct Atmos3DModelSwitchTests {
    private static let valid = "2026-12-12T12:00:00Z"

    private func repo(icon: [Atmos3DRun]) throws -> MockBriefingRepository {
        let r = MockBriefingRepository()
        r.atmos3dStepBytes = try Data(contentsOf: Atmos3DTests.fixtureDir.appendingPathComponent("step.a3d"))
        r.atmos3dManifests["ecmwf"] = Atmos3DManifest(model: "ecmwf", runs: [
            Atmos3DRun(model: "ecmwf", initTime: "2026-12-12T00:00:00Z", steps: [
                Atmos3DStepEntry(hour: 9, valid: "2026-12-12T09:00:00Z"),
                Atmos3DStepEntry(hour: 12, valid: Self.valid),
            ]),
        ])
        r.atmos3dManifests["icon"] = Atmos3DManifest(model: "icon", runs: icon)
        return r
    }

    private func opened(_ r: MockBriefingRepository) async throws -> Atmos3DViewModel {
        let vm = Atmos3DViewModel(repository: r)
        let validMs = try #require(A3DTime.ms(Self.valid))
        await vm.open(.atValid(model: "ecmwf", validMs: validMs))?.value
        #expect(vm.step?.hour == 12 && vm.stepData != nil && vm.message == nil)
        return vm
    }

    @Test func switchingKeepsTheValidTimeAndTakesTheNewestRunWithThatStep() async throws {
        let r = try repo(icon: [
            Atmos3DRun(model: "icon", initTime: "2026-12-12T00:00:00Z", steps: [Atmos3DStepEntry(hour: 12, valid: Self.valid)]),
            Atmos3DRun(model: "icon", initTime: "2026-12-12T06:00:00Z", steps: [Atmos3DStepEntry(hour: 6, valid: Self.valid)]),
            // Newest run, but no step at the valid time: never a neighbouring hour.
            Atmos3DRun(model: "icon", initTime: "2026-12-12T09:00:00Z", steps: [Atmos3DStepEntry(hour: 6, valid: "2026-12-12T15:00:00Z")]),
        ])
        let vm = try await opened(r)
        let settings = vm.settings.toggled(.fronts)
        vm.setSettings(settings)
        await vm.selectModel("icon")?.value
        #expect(vm.model == "icon")
        #expect(vm.run?.model == "icon" && vm.run?.initTime == "2026-12-12T06:00:00Z")
        #expect(vm.step?.hour == 6 && vm.step?.valid == Self.valid)
        #expect(vm.message == nil && vm.stepData != nil)
        #expect(vm.settings == settings)
        #expect(r.atmos3dStepRequests.last.map { "\($0.model)|\($0.initTime)|\($0.hour)" } == "icon|2026-12-12T06:00:00Z|6")
        // Each model's list is fetched once, then kept.
        await vm.selectModel("ecmwf")?.value
        #expect(vm.run?.model == "ecmwf" && vm.step?.hour == 12)
        #expect(r.atmos3dManifestRequests == ["ecmwf", "icon"])
    }

    @Test func noCoverShowsTheMessageAndSwitchingBackRestoresTheScene() async throws {
        let r = try repo(icon: [
            Atmos3DRun(model: "icon", initTime: "2026-12-12T00:00:00Z", steps: [Atmos3DStepEntry(hour: 9, valid: "2026-12-12T09:00:00Z")]),
        ])
        let vm = try await opened(r)
        await vm.selectModel("icon")?.value
        #expect(vm.model == "icon" && vm.drawnModel == "icon")
        #expect(vm.message == Atmos3DChooser.noCover)
        // Nothing of the other model or another hour under the message, and no picker.
        #expect(vm.stepData == nil && vm.scene == nil && vm.run == nil && vm.pickerSteps.isEmpty)
        #expect(!vm.loading)
        #expect(vm.validMs == A3DTime.ms(Self.valid))
        await vm.selectModel("ecmwf")?.value
        #expect(vm.model == "ecmwf" && vm.message == nil)
        #expect(vm.run?.initTime == "2026-12-12T00:00:00Z" && vm.step?.hour == 12 && vm.stepData != nil)
    }

    @Test func aFailedListShowsWhyAndSwitchingBackRestoresTheScene() async throws {
        let r = try repo(icon: [])
        r.atmos3dManifests["icon"] = nil
        let vm = try await opened(r)
        await vm.selectModel("icon")?.value
        #expect(vm.message?.hasPrefix("The 3D snapshot list did not load") == true)
        #expect(vm.stepData == nil && vm.scene == nil && !vm.loading)
        await vm.selectModel("ecmwf")?.value
        #expect(vm.message == nil && vm.step?.hour == 12 && vm.stepData != nil)
    }

    @Test func aQuickSwitchBackNeverDrawsTheModelLeftBehind() async throws {
        let r = try repo(icon: [
            Atmos3DRun(model: "icon", initTime: "2026-12-12T06:00:00Z", steps: [Atmos3DStepEntry(hour: 6, valid: Self.valid)]),
        ])
        let vm = try await opened(r)
        vm.selectModel("icon")
        await vm.selectModel("ecmwf")?.value
        #expect(vm.model == "ecmwf" && vm.run?.model == "ecmwf" && vm.step?.hour == 12 && vm.message == nil)
        #expect(!r.atmos3dStepRequests.contains { $0.model == "icon" })
    }

    @Test func legendFollowsTheModelWhenNothingIsDrawn() {
        let icing = { (m: String?) in A3DLegend.items(nil, A3DSettings(), model: m).first { $0.title == "Icing proxy" }?.text ?? "" }
        #expect(icing("icon").hasPrefix("Not available for ICON-EU"))
        #expect(!icing("ecmwf").hasPrefix("Not available"))
    }
}
