//
//  CrossSectionLensTests.swift
//  flyfun-weatherTests
//
//  #605 — the cross-section layer model behind the layer bar: the seven
//  families, Emulate × Focus composition (port of web #591), pick-any clouds,
//  the compact family chip, and the graded methods read off the advisories
//  manifest. The web asserts the same contracts in layer-registry / advisory-
//  presets / advisory-highlights tests.
//
//  One serialized @MainActor suite: every test builds a CrossSectionViewModel,
//  which reads and writes shared UserDefaults keys. A class, so `deinit` can
//  clear them after each test as well as before — a lens left persisted leaked
//  into the UI journeys that run on the same simulator.
//

import Testing
import Foundation
@testable import flyfun_weather

// MARK: - Builders

private func perModel(_ model: String, method: String?) -> ModelAdvisoryResult {
    ModelAdvisoryResult(
        model: model, status: "amber", detail: "d",
        affectedPoints: 1, totalPoints: 10, affectedPct: 10,
        affectedNm: 5, totalNm: 50, domainNm: nil,
        affectedDomain: nil, crossCheck: nil, mitigations: nil,
        highlights: nil, primaryMethodId: method)
}

private func advisory(_ id: String, rep: String? = "ecmwf", _ perModel: [ModelAdvisoryResult]) -> RouteAdvisoryResult {
    RouteAdvisoryResult(
        advisoryId: id, aggregateStatus: "amber", aggregateDetail: "d",
        perModel: perModel, parametersUsed: [:], aggregateMitigations: nil,
        representativeModel: rep)
}

private func manifest(_ advisories: [RouteAdvisoryResult]) -> AdvisoriesResponse {
    AdvisoriesResponse(
        advisories: advisories, catalog: [], routeName: "r",
        cruiseAltitudeFt: 6000, flightCeilingFt: 11000, totalDistanceNm: 50,
        models: ["ecmwf", "gfs"], aggregation: "worst", airportConditions: nil)
}

extension CrossSectionSharedStateTests {
    @MainActor
    @Suite(.serialized) final class CrossSectionLensTests {

        init() { Self.clearDefaults() }
        deinit { Self.clearDefaults() }

        nonisolated private static func clearDefaults() {
            for key in CrossSectionViewModel.persistedDefaultsKeys {
                UserDefaults.standard.removeObject(forKey: key)
            }
        }

        /// The layers of one method group currently on.
        private func on(_ vm: CrossSectionViewModel, in group: LayerGroup) -> [String] {
            CrossSectionLayer.layerIds(in: group).filter { vm.isLayerOn($0) }
        }

        // MARK: Families

        @Test func everyToggleableGroupBelongsToExactlyOneFamily() {
            // A group missing from a family would vanish from the bar with no error.
            for group in LayerGroup.allCases where !LayerFamily.familylessGroups.contains(group) {
                let owners = LayerFamily.allCases.filter { $0.groups.contains(group) }
                #expect(owners.count == 1, "\(group) owned by \(owners)")
            }
            for group in LayerFamily.familylessGroups {
                #expect(LayerFamily.family(for: group) == nil)
            }
        }

        @Test func bootDefaultsCoverEveryLayer() {
            for layer in CrossSectionLayer.allLayers {
                #expect(CrossSectionPresets.bootDefaults[layer.id] != nil, "\(layer.id) missing")
            }
        }

        @Test func familySummaryNamesAnswersThenCounts() {
            let vm = CrossSectionViewModel()  // web-default boot
            let icing = LayerFamily.icing.summary(enabledLayers: vm.enabledLayers, cloudStyle: vm.cloudStyle)
            #expect(icing.text == "Ogimet-NWP" && !icing.off)
            let clouds = LayerFamily.clouds.summary(enabledLayers: vm.enabledLayers, cloudStyle: vm.cloudStyle)
            #expect(clouds.text == "NWP · Square")
            let levels = LayerFamily.levels.summary(enabledLayers: vm.enabledLayers, cloudStyle: vm.cloudStyle)
            #expect(levels.text == "4 on")

            vm.applyEmulation("gramet")  // 0°C + cruise only, no stability lines
            let grametLevels = LayerFamily.levels.summary(enabledLayers: vm.enabledLayers, cloudStyle: vm.cloudStyle)
            #expect(grametLevels.text == "0°C + cruise")
            let stability = LayerFamily.stability.summary(enabledLayers: vm.enabledLayers, cloudStyle: vm.cloudStyle)
            #expect(stability.text == "off" && stability.off)

            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["convective"]!)
            let lines = LayerFamily.stability.summary(enabledLayers: vm.enabledLayers, cloudStyle: vm.cloudStyle)
            #expect(lines.text == "3 on")
        }

        // MARK: Emulate

        @Test func freshInstallBootsFlyFunWithSquareClouds() {
            // As the web boots: our own conventions, standard theme, square NWP clouds.
            let vm = CrossSectionViewModel()
            #expect(vm.activeEmulation == nil)
            #expect(vm.themeId == .standard)
            #expect(vm.cloudStyle == .square)
            #expect(on(vm, in: .clouds) == ["square-nwp-cloud-bands"])
        }

        @Test func emulationReadsBackAsTheMethodsItChose() {
            let gramet = CrossSectionPresets.methods(from: CrossSectionPresets.emulation("gramet")!)
            #expect(gramet.methods == [.clouds: "nwp", .icing: "ogimet_nwp", .turbulence: "ri", .convection: "nwp"])
            #expect(gramet.cloudStyle == .natural)
            let windy = CrossSectionPresets.methods(from: CrossSectionPresets.emulation("windy")!)
            #expect(windy.methods[.icing] == "sfip_nwp")
            let foreflight = CrossSectionPresets.methods(from: CrossSectionPresets.emulation("foreflight")!)
            #expect(foreflight.methods[.icing] == "ogimet_dd")
            #expect(foreflight.methods[.clouds] == "dd")
            #expect(foreflight.cloudStyle == .square)
        }

        @Test func emulationNeverTouchesTheObservedLayers() {
            let vm = CrossSectionViewModel()
            vm.toggleLayer("observed-surface")  // on
            vm.applyEmulation("foreflight")
            #expect(vm.isLayerOn("observed-surface"))
            #expect(vm.isLayerOn("observed-tops"))
        }

        @Test func pickingAnEmulationSetsItsTheme() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation("windy")
            #expect(vm.themeId == .light)
            vm.applyEmulation("foreflight")
            #expect(vm.themeId == .highContrast)
            vm.applyEmulation(nil)  // FlyFun draws the user's own theme (none → standard, #647)
            #expect(vm.themeId == .standard)
            #expect(vm.activeEmulation == nil)
        }

        @Test func flyFunAppliesTheGradedMethodsOneOfEach() {
            let vm = CrossSectionViewModel()
            vm.setGradedMethods([.clouds: "dd", .icing: "sfip_nwp", .convection: "thermo"])
            vm.applyEmulation(nil)
            #expect(on(vm, in: .icing) == ["sfip-bands"])
            #expect(on(vm, in: .convection) == ["thermo-convective-bg"])
            #expect(on(vm, in: .clouds) == ["square-cloud-bands"])  // DD, in the square style already drawn
            #expect(on(vm, in: .turbulence) == ["cat-bands"])
        }

        @Test func manualEditDropsTheLensButKeepsTheEmulation() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation("windy")
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            vm.toggleLayer("cat-bands")
            #expect(vm.activeAdvisoryPreset == nil)
            #expect(vm.activeEmulation == "windy")
        }

        @Test func emulationIsRestoredAndMigrated() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation("foreflight")
            #expect(CrossSectionViewModel().activeEmulation == "foreflight")

            vm.applyEmulation(nil)
            #expect(CrossSectionViewModel().activeEmulation == nil)

            // Pre-#605 install: a stored layer map matching Windy, no emulation key.
            UserDefaults.standard.removeObject(forKey: "crossSectionEmulation")
            let windy = CrossSectionPresets.bootDefaults.merging(CrossSectionPresets.windy) { $1 }
            UserDefaults.standard.set(try! JSONEncoder().encode(windy), forKey: "crossSectionEnabledLayers")
            #expect(CrossSectionViewModel().activeEmulation == "windy")
        }

        @Test func anUpgraderFromTheGrametBootKeepsGrametAndNaturalClouds() {
            // Before #804 a fresh install booted GRAMET: the stored map is the
            // GRAMET one, with or without the emulation key (pre-#605 had none).
            // The new square default must not repaint it.
            let oldBoot = CrossSectionPresets.bootDefaults.merging(CrossSectionPresets.gramet) { $1 }
            UserDefaults.standard.set(try! JSONEncoder().encode(oldBoot), forKey: "crossSectionEnabledLayers")
            for emulationKey in ["gramet", nil] {
                if let emulationKey {
                    UserDefaults.standard.set(emulationKey, forKey: "crossSectionEmulation")
                } else {
                    UserDefaults.standard.removeObject(forKey: "crossSectionEmulation")
                }
                let vm = CrossSectionViewModel()
                #expect(vm.activeEmulation == "gramet")
                #expect(vm.cloudStyle == .natural)
                #expect(on(vm, in: .clouds) == ["nwp-cloud-bands"])
            }
        }

        // MARK: Focus × Emulate

        @Test func focusResolvesThroughTheEmulationsMethods() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation("windy")
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            #expect(on(vm, in: .icing) == ["sfip-bands"])
            // Windy's NWP source, in the pilot's own style (square until chosen),
            // as the web resolves a lens through `vizSettings.cloudStyle`.
            #expect(on(vm, in: .clouds) == ["square-nwp-cloud-bands"])
            #expect(on(vm, in: .turbulence).isEmpty)  // not in the icing lens
            #expect(vm.activeEmulation == "windy")
            #expect(vm.activeAdvisoryPreset == "icing")
        }

        @Test func changingTheEmulationReappliesTheFocusLens() {
            let vm = CrossSectionViewModel()
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            vm.applyEmulation("foreflight")
            // ForeFlight's icing and cloud methods, still only the icing lens's groups.
            #expect(on(vm, in: .icing) == ["icing-bands"])
            #expect(on(vm, in: .clouds) == ["square-cloud-bands"])
            #expect(on(vm, in: .turbulence).isEmpty)
            #expect(vm.activeAdvisoryPreset == "icing")
        }

        @Test func focusCustomKeepsTheEmulationAndTheLayers() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation("windy")
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["clouds"]!)
            let before = vm.enabledLayers
            vm.clearAdvisoryPreset()
            #expect(vm.activeEmulation == "windy")
            #expect(vm.enabledLayers == before)
        }

        @Test func basicShowsOneOfEachMethodGroup() {
            let vm = CrossSectionViewModel()
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["basic"]!)
            for group in CrossSectionPresets.methodGroups {
                #expect(on(vm, in: group).count == 1, "\(group)")
            }
            #expect(vm.isLayerOn("freezing-level"))
        }

        @Test func lateGradedMethodsReResolveAnIntactFlyFunLens() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation(nil)
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)  // engine default: Ogimet-NWP
            #expect(on(vm, in: .icing) == ["icing-ogimet-nwp-bands"])
            vm.setGradedMethods([.clouds: "nwp", .icing: "sfip_nwp", .convection: "nwp"])
            #expect(on(vm, in: .icing) == ["sfip-bands"])
            #expect(vm.activeAdvisoryPreset == "icing")
        }

        @Test func lateGradedMethodsNeverClobberATunedView() {
            let vm = CrossSectionViewModel()
            vm.applyEmulation(nil)
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            vm.toggleLayer("icing-bands")  // a manual edit drops the lens
            let tuned = vm.enabledLayers
            vm.setGradedMethods([.icing: "sfip_nwp"])
            #expect(vm.enabledLayers == tuned)
            // Under an emulation the lens resolves through the emulation's methods.
            vm.applyEmulation("gramet")
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            let gramet = vm.enabledLayers
            vm.setGradedMethods([.icing: "ogimet_dd"])
            #expect(vm.enabledLayers == gramet)
        }

        @Test func advisoryChipMethodsOverrideOnlyItsGroup() {
            let adv = advisory("icing_escape", [perModel("ecmwf", method: "ogimet_dd")])
            let methods = CrossSectionPresets.advisoryMethodOverrides(
                adv, model: "ecmwf", methods: [.icing: "sfip_nwp", .clouds: "nwp"])
            #expect(methods == [.icing: "ogimet_dd", .clouds: "nwp"])
            // No primary method on that model (e.g. GREEN) → the user's own methods.
            #expect(CrossSectionPresets.advisoryMethodOverrides(adv, model: "gfs", methods: [.icing: "sfip_nwp"])
                    == [.icing: "sfip_nwp"])
        }

        // MARK: Compact family chip

        @Test func familyChipResolvesThePreferredMethod() {
            let vm = CrossSectionViewModel()
            vm.setFamily(.icing, on: false)
            #expect(on(vm, in: .icing).isEmpty)
            vm.setGradedMethods([.icing: "sfip_nwp"])
            vm.applyEmulation(nil)
            vm.setFamily(.icing, on: false)
            vm.setFamily(.icing, on: true)
            #expect(on(vm, in: .icing) == ["sfip-bands"])
        }

        @Test func familyChipRestoresEveryDefaultLine() {
            let vm = CrossSectionViewModel()
            vm.setFamily(.levels, on: false)
            vm.setFamily(.levels, on: true)
            for id in ["freezing-level", "minus-10c", "minus-20c", "reference-lines"] {
                #expect(vm.isLayerOn(id), "\(id)")
            }
            vm.setFamily(.stability, on: true)
            for id in ["lcl", "lfc", "el"] { #expect(vm.isLayerOn(id), "\(id)") }
            #expect(!vm.isLayerOn("inversion-bands"))
        }

        @Test func noneClearsTheWholeGroup() {
            let vm = CrossSectionViewModel()
            vm.toggleLayer("sfip-bands")
            vm.clearGroup(.icing)
            #expect(on(vm, in: .icing).isEmpty)
        }

        // MARK: Clouds

        @Test func cloudSourcesArePickAnyInOneStyle() {
            let vm = CrossSectionViewModel()  // NWP square
            vm.toggleCloudSource(.dd)
            #expect(Set(on(vm, in: .clouds)) == ["square-nwp-cloud-bands", "square-cloud-bands"])
            vm.setCloudStyle(.natural)
            #expect(Set(on(vm, in: .clouds)) == ["nwp-cloud-bands", "cloud-bands"])
            vm.toggleCloudSource(.nwp)
            #expect(on(vm, in: .clouds) == ["cloud-bands"])
            #expect(vm.cloudStyle == .natural)
        }

        @Test func aChosenStyleSurvivesLensesAndChipsWhileEmulating() {
            // GRAMET paints natural clouds when picked; once the pilot picks
            // Square, no later lens or chip may repaint it natural — including
            // after a lens that switched the clouds off (Turbulence).
            let vm = CrossSectionViewModel()
            vm.applyEmulation("gramet")
            #expect(vm.cloudStyle == .natural)
            vm.setCloudStyle(.square)
            #expect(on(vm, in: .clouds) == ["square-nwp-cloud-bands"])

            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["turbulence"]!)
            #expect(on(vm, in: .clouds).isEmpty)
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["clouds"]!)
            #expect(on(vm, in: .clouds) == ["square-nwp-cloud-bands"])

            vm.setFamily(.clouds, on: false)
            vm.setFamily(.clouds, on: true)
            #expect(on(vm, in: .clouds) == ["square-nwp-cloud-bands"])
            #expect(vm.cloudStyle == .square)
            #expect(CrossSectionViewModel().cloudStyle == .square)  // and across a relaunch
        }

        @Test func anUpgraderOnGrametGetsSquareFromTheFirstLens() {
            // No style ever chosen: the square default wins as soon as a lens
            // resolves the clouds, rather than inheriting GRAMET's natural.
            let vm = CrossSectionViewModel()
            vm.applyEmulation("gramet")
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            #expect(on(vm, in: .clouds) == ["square-nwp-cloud-bands"])
        }

        // MARK: Air-mass boundary

        @Test func emulationsLeaveTheBoundaryAloneAndAFocusTurnsItOff() {
            // No emulation names the experimental overlay; a focus shows only
            // its own layers, the boundary included (#1139, web RESET_GROUPS).
            let vm = CrossSectionViewModel()
            vm.toggleLayer("fronts-markers")
            vm.applyEmulation("gramet")
            vm.applyEmulation(nil)
            #expect(vm.isLayerOn("fronts-markers"))
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            #expect(!vm.isLayerOn("fronts-markers"))
        }

        // MARK: Observed focus and strict focuses (#1139)

        /// Groups a focus leaves alone: terrain, the cruise reference, the highlight.
        private let backgroundGroups: Set<LayerGroup> = [.terrain, .reference, .highlight]

        @Test func observedTurnsOnEveryConditionsLayerModelCloudsAndZeroDegrees() {
            let vm = CrossSectionViewModel()
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["observed"]!)
            let observed = CrossSectionLayer.layerIds(in: .conditions)
            #expect(Set(observed) == ["current-conditions", "observed-surface", "observed-radar", "observed-tops"])
            let on = Set(CrossSectionLayer.allLayers.map(\.id).filter { vm.isLayerOn($0) })
            #expect(on == Set(observed).union(["square-nwp-cloud-bands", "freezing-level", "terrain", "reference-lines"]))
        }

        @Test func everyFocusTurnsOffEveryLayerItDoesNotList() {
            for preset in CrossSectionPresets.advisoryList {
                let vm = CrossSectionViewModel()
                // Everything on first, so a layer the focus forgets stays visible.
                for layer in CrossSectionLayer.allLayers where !vm.isLayerOn(layer.id) { vm.toggleLayer(layer.id) }
                vm.applyAdvisoryPreset(preset)
                var expected: Set<String> = []
                for group in preset.groups {
                    if let id = CrossSectionPresets.preferredLayer(for: group, method: vm.effectiveMethods[group], cloudStyle: .square) {
                        expected.insert(id)
                    }
                }
                expected.formUnion(preset.lines)
                for group in preset.allOfGroups { expected.formUnion(CrossSectionLayer.layerIds(in: group)) }
                for layer in CrossSectionLayer.allLayers where !backgroundGroups.contains(layer.group) {
                    #expect(vm.isLayerOn(layer.id) == expected.contains(layer.id), "\(preset.id): \(layer.id)")
                }
            }
        }

        @Test func observedThenIcingLeavesNoObservedLayerOn() {
            let vm = CrossSectionViewModel()
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["observed"]!)
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            #expect(on(vm, in: .conditions).isEmpty)
        }

        @Test func routeGraphPerFocusMatchesTheAgreedTable() {
            let table = Dictionary(uniqueKeysWithValues: CrossSectionPresets.advisoryList.map {
                ($0.id, "\($0.routeGraph?.left ?? "-")|\($0.routeGraph?.right ?? "-")")
            })
            #expect(table == [
                "basic": "headwind|precipitation",
                "icing": "temperature|ceiling-nwp",
                "clouds": "cloud-cover|ceiling-nwp",
                "convective": "cape|precipitation",
                "turbulence": "headwind|crosswind",
                "vfr": "precipitation|ceiling-nwp",
                "ifr": "cape|ceiling-nwp",
                "observed": "observed-rain-rate|observed-flash-rate",
            ])
            // Every id is a real iOS route-graph metric.
            for p in CrossSectionPresets.advisoryList {
                #expect(RouteGraphMetrics.metric(byId: p.routeGraph!.left) != nil, "\(p.id)")
                #expect(RouteGraphMetrics.metric(byId: p.routeGraph!.right) != nil, "\(p.id)")
            }
        }

        @Test func applyingAFocusRequestsItsGraphEachTime() {
            let vm = CrossSectionViewModel()
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            let first = vm.lensRouteGraph
            #expect(first?.left == "temperature" && first?.right == "ceiling-nwp")
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["icing"]!)
            #expect(vm.lensRouteGraph != first)  // a re-pick lands again
            vm.applyEmulation("gramet")           // an emulation re-apply does not
            #expect(vm.lensRouteGraph?.serial == (first?.serial ?? 0) + 1)
        }

        @Test func basicIsShownAsOverview() {
            #expect(CrossSectionPresets.advisory["basic"]?.label == "Overview")
            #expect(CrossSectionPresets.advisoryOrder.last == "observed")
        }

        @Test func observedIsListedOnlyWithObservedData() {
            let none = Set(CrossSectionLayer.layerIds(in: .conditions))
            #expect(!CrossSectionPresets.hasObservedData(unavailable: none))
            #expect(!CrossSectionPresets.listedAdvisories(unavailable: none).contains { $0.id == "observed" })
            var onlyTops = none
            onlyTops.remove("observed-tops")
            #expect(CrossSectionPresets.listedAdvisories(unavailable: onlyTops).contains { $0.id == "observed" })
        }

        @Test func aStoredObservedFocusShowsOverviewOnAFlightWithoutObservedData() {
            let vm = CrossSectionViewModel()
            vm.applyAdvisoryPreset(CrossSectionPresets.advisory["observed"]!)
            // The fixture briefing has no snapshot observations.
            vm.update(routeAnalyses: FixtureBriefingData.routeAnalyses, elevation: nil, model: "ecmwf",
                      observedSettled: false)
            #expect(vm.activeAdvisoryPreset == "observed")  // still loading: no decision
            vm.update(routeAnalyses: FixtureBriefingData.routeAnalyses, elevation: nil, model: "ecmwf")
            #expect(vm.activeAdvisoryPreset == "basic")
            #expect(on(vm, in: .conditions).isEmpty)
            // Not saved: the next flight opens on Observed again.
            #expect(CrossSectionViewModel().activeAdvisoryPreset == "observed")
        }

        // MARK: Graded methods

        @Test func gradedMethodsComeFromTheRepresentativeModel() {
            let m = manifest([
                advisory("icing_escape", [perModel("gfs", method: "ogimet_dd"), perModel("ecmwf", method: "sfip_nwp")]),
                advisory("vfr_feasibility", [perModel("ecmwf", method: "nwp_synthesized")]),
                advisory("convective", [perModel("ecmwf", method: nil)]),
            ])
            let methods = CrossSectionPresets.gradedMethods(from: m)
            #expect(methods[.icing] == "sfip_nwp")
            #expect(methods[.clouds] == "nwp")        // synthesized draws on the NWP band
            #expect(methods[.convection] == "nwp")    // silent → engine default
            #expect(CrossSectionPresets.gradedMethods(from: nil) == CrossSectionPresets.engineMethodDefaults)
        }

        @Test func unknownGradedMethodFallsBackToTheGroupDefault() {
            // IENG has no iOS layer.
            #expect(CrossSectionPresets.preferredLayer(for: .icing, method: "ieng", cloudStyle: .square)
                    == "icing-ogimet-nwp-bands")
        }
    }
}
