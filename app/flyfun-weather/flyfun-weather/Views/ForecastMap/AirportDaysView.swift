import SwiftUI
import UIKit

/// The Days view of the forecast-map airport card (#1158): one airport over
/// every forecast day, from `GET /maps/airport-days`. The server computes every
/// mode and every summary; this view only lays it out. Mirrors the web
/// `airport-days-view.ts` (agreed design "E, vertical meteogram"):
///
/// - A folded day is one row: the date, the numbers (lowest ceiling with its
///   hour, strongest wind with gust), then the category strip on the right under
///   one shared hour header, so hours line up across days like a calendar. D+6
///   (06/12/18Z only) leaves gaps.
/// - Every day starts folded. Tapping the row opens the day (on a phone the
///   strip cells are too small to be tap targets): its hour rows (category,
///   ceiling, visibility and wind as bars on the map's scales) and per-model
///   strips. Tapping an hour row moves the map to that slot; the card stays on Days.
///
/// No grade and no "best window": the rows say what the models show.
struct AirportDaysView: View {
    let viewModel: ForecastMapViewModel
    let icao: String
    let catalog: ForecastMapCatalog

    /// Column widths shared by the header, the folded rows and the model strips.
    private static let dateWidth: CGFloat = 58
    private static let cellWidth: CGFloat = 26
    private static let cellHeight: CGFloat = 20

    var body: some View {
        VStack(alignment: .leading, spacing: Theme.spacingS) {
            if let data = viewModel.airportDays, data.icao == icao {
                content(data)
            } else if let error = viewModel.airportDaysError {
                Text("Couldn't load the days: \(error)")
                    .font(.caption).foregroundStyle(Theme.textMuted)
            } else {
                HStack(spacing: 8) {
                    ProgressView()
                    Text("Loading the days…").font(.caption).foregroundStyle(Theme.textMuted)
                }
                .frame(maxWidth: .infinity, minHeight: 80)
            }
        }
        .task(id: icao) { await viewModel.loadAirportDays(icao: icao) }
    }

    // MARK: - Content

    @ViewBuilder private func content(_ data: AirportDaysResponse) -> some View {
        let mode = viewModel.daysMode
        modePicker(mode)
        headerRow(grid: data.hours)
        ForEach(data.days) { day in
            dayBlock(day, grid: data.hours, mode: mode)
        }
        if let missing = data.missingSlots, !missing.isEmpty {
            Text("No data yet for \(missing.joined(separator: ", ")).")
                .font(.caption2).foregroundStyle(Theme.textMuted)
        }
        Text("Darker: night or twilight. Faded: already passed. Bars use the map's colours; ceiling to 5000 ft, visibility to 10 km, wind to 40 kt (tick = gust).")
            .font(.caption2).foregroundStyle(Theme.textMuted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func modePicker(_ mode: String) -> some View {
        Picker("Models", selection: Binding(
            get: { mode },
            set: { viewModel.daysModeOverride = $0 }
        )) {
            ForEach(AirportDaysFormat.modes, id: \.self) { m in
                Text(AirportDaysFormat.modeLabel(m)).tag(m)
            }
        }
        .pickerStyle(.segmented)
        .accessibilityLabel("Models shown in the days")
    }

    private func headerRow(grid: [Int]) -> some View {
        HStack(spacing: 6) {
            Color.clear.frame(width: Self.dateWidth, height: 1)
            Text("Lowest ceiling · max wind")
                .font(.caption2).foregroundStyle(Theme.textMuted)
                .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 1) {
                ForEach(grid, id: \.self) { h in
                    Text(AirportDaysFormat.hh(h))
                        .font(.caption2).monospacedDigit().foregroundStyle(Theme.textMuted)
                        .frame(width: Self.cellWidth)
                }
            }
        }
        .accessibilityHidden(true)
    }

    // MARK: - One day

    @ViewBuilder private func dayBlock(_ day: AirportDaysDay, grid: [Int], mode: String) -> some View {
        let isOpen = viewModel.openDays.contains(day.date)
        VStack(alignment: .leading, spacing: 4) {
            Button {
                withAnimation(.easeInOut(duration: 0.15)) { viewModel.toggleDay(day.date) }
            } label: {
                foldedRow(day, grid: grid, mode: mode, isOpen: isOpen)
            }
            .buttonStyle(.plain)
            .accessibilityHint(isOpen ? "Folds the day" : "Opens the day's hours")
            if isOpen, day.modes[mode] != nil {
                hourRows(day, mode: mode)
                modelStrips(day, grid: grid, mode: mode)
                let note = AirportDaysFormat.dayNote(day, mode: mode)
                if !note.isEmpty {
                    Text(note).font(.caption2).foregroundStyle(Theme.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(.vertical, 3)
        .overlay(Divider(), alignment: .bottom)
    }

    private func foldedRow(_ day: AirportDaysDay, grid: [Int], mode: String, isOpen: Bool) -> some View {
        let block = day.modes[mode]
        return HStack(spacing: 6) {
            HStack(spacing: 3) {
                Image(systemName: isOpen ? "chevron.down" : "chevron.right")
                    .font(.system(size: 9, weight: .semibold)).foregroundStyle(Theme.textMuted)
                Text(AirportDaysFormat.dayLabel(day.date))
                    .font(.caption.weight(.semibold)).foregroundStyle(Theme.text)
            }
            .frame(width: Self.dateWidth, alignment: .leading)
            if let block {
                Text(AirportDaysFormat.summaryText(block.summary))
                    .font(.caption).monospacedDigit().foregroundStyle(Theme.text)
                    .lineLimit(1).minimumScaleFactor(0.7)
                    .frame(maxWidth: .infinity, alignment: .leading)
                strip(day, grid: grid, mode: mode, labels: true, outlineSelected: true)
            } else {
                Text("No \(AirportDaysFormat.modeLabel(mode)) data")
                    .font(.caption).foregroundStyle(Theme.textMuted)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        // The shape goes outside the height, so the whole 32 pt row takes the tap.
        .frame(minHeight: 32)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private func strip(_ day: AirportDaysDay, grid: [Int], mode: String, labels: Bool, outlineSelected: Bool) -> some View {
        HStack(spacing: 1) {
            ForEach(Array(AirportDaysFormat.stripCells(day, gridHours: grid, mode: mode).enumerated()), id: \.offset) { _, cell in
                if let cell {
                    categoryCell(day: day, index: cell.index, category: cell.category, label: labels,
                                 selected: outlineSelected && isSelected(day, hour: cell.hour))
                } else {
                    Color.clear.frame(width: Self.cellWidth, height: Self.cellHeight)
                }
            }
        }
    }

    private func categoryCell(day: AirportDaysDay, index: Int, category: String?, label: Bool, selected: Bool) -> some View {
        let meta = index < day.slots.count ? day.slots[index] : nil
        let bg = category.map { catalog.categoryColor($0) }
        return ZStack {
            if let bg {
                Rectangle().fill(Color(uiColor: bg))
            } else {
                Rectangle().stroke(Theme.border, style: StrokeStyle(lineWidth: 1, dash: [2, 2]))
            }
            if meta?.isDaylight == false { Rectangle().fill(Color.black.opacity(0.25)) }
            if label, let category, let bg {
                Text(category)
                    .font(.system(size: 8, weight: .semibold))
                    .lineLimit(1).minimumScaleFactor(0.6)
                    .foregroundStyle(Color(uiColor: bg.readableText))
            }
        }
        .frame(width: Self.cellWidth, height: Self.cellHeight)
        .opacity(meta?.past == true ? 0.4 : 1)
        .overlay(selected ? Rectangle().stroke(Theme.text, lineWidth: 2) : nil)
    }

    private func isSelected(_ day: AirportDaysDay, hour: Int) -> Bool {
        viewModel.selectedDay == day.day && viewModel.selectedHour == hour
    }

    // MARK: - Opened day: hour rows

    private func hourRows(_ day: AirportDaysDay, mode: String) -> some View {
        let values = day.modes[mode]?.slots ?? []
        return VStack(spacing: 2) {
            HStack(spacing: 4) {
                Text("Time").frame(width: 32, alignment: .leading)
                Text("Cat").frame(width: 30, alignment: .leading)
                Text("Ceiling").frame(maxWidth: .infinity, alignment: .leading)
                Text("Vis").frame(maxWidth: .infinity, alignment: .leading)
                Text("Wind").frame(maxWidth: .infinity, alignment: .leading)
            }
            .font(.caption2).foregroundStyle(Theme.textMuted)
            ForEach(Array(day.hours.enumerated()), id: \.offset) { i, hour in
                if i < values.count, let v = values[i] {
                    hourRow(day, index: i, hour: hour, values: v)
                }
            }
        }
        .padding(.leading, 8)
    }

    private func hourRow(_ day: AirportDaysDay, index: Int, hour: Int, values v: AirportDaysSlotValues) -> some View {
        let meta = index < day.slots.count ? day.slots[index] : nil
        let selected = isSelected(day, hour: hour)
        let wind = WindFormat.wind(speed: v.windSpeedKt, dir: v.windDirDeg, gust: v.windGustKt) ?? "—"
        return Button {
            viewModel.selectSlot(day: day.day, hour: hour)
        } label: {
            HStack(spacing: 4) {
                Text("\(AirportDaysFormat.hh(hour))Z")
                    .font(.caption2).monospacedDigit()
                    .foregroundStyle(meta?.isDaylight == false ? Theme.textMuted : Theme.text)
                    .frame(width: 32, alignment: .leading)
                categoryCell(day: day, index: index, category: v.flightCategory, label: true, selected: false)
                    .frame(width: 30, alignment: .leading)
                bar(AirportDaysFormat.barFraction(v.ceilingFt, full: AirportDaysFormat.barFullCeilingFt, nilIsFull: true),
                    color: catalog.valueColor(metric: "ceiling_ft", value: v.ceilingFt),
                    text: AirportDaysFormat.ceilingText(v.ceilingFt))
                bar(AirportDaysFormat.barFraction(v.visibilityM ?? AirportDaysFormat.barFullVisibilityM,
                                                  full: AirportDaysFormat.barFullVisibilityM),
                    color: catalog.valueColor(metric: "visibility_m", value: v.visibilityM),
                    text: v.visibilityM.map(Self.visibilityText) ?? "—")
                bar(AirportDaysFormat.barFraction(v.windSpeedKt ?? 0, full: AirportDaysFormat.barFullWindKt),
                    color: catalog.valueColor(metric: "wind_speed_kt", value: v.windSpeedKt),
                    text: wind,
                    tick: v.windGustKt.map { min(1, $0 / AirportDaysFormat.barFullWindKt) })
            }
            .padding(.vertical, 2)
            .background(selected ? Theme.primary.opacity(0.12) : .clear)
            .opacity(meta?.past == true ? 0.5 : 1)
            .frame(minHeight: 30)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(AirportDaysFormat.dayLabel(day.date)) \(AirportDaysFormat.hh(hour))Z, \(v.flightCategory ?? "no data"), ceiling \(AirportDaysFormat.ceilingText(v.ceilingFt)), wind \(wind) knots")
        .accessibilityHint("Shows this hour on the map")
    }

    /// A value bar: a coloured fill to `fraction` of the column with the value
    /// written over it, and an optional gust tick.
    private func bar(_ fraction: Double, color: UIColor, text: String, tick: Double? = nil) -> some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                RoundedRectangle(cornerRadius: 2)
                    .fill(Color(uiColor: color).opacity(0.85))
                    .frame(width: geo.size.width * 0.6 * fraction)
                if let tick {
                    Rectangle().fill(Theme.text).frame(width: 1.5, height: 10)
                        .offset(x: geo.size.width * 0.6 * tick)
                }
                Text(text)
                    .font(.system(size: 10)).monospacedDigit().foregroundStyle(Theme.text)
                    .lineLimit(1).minimumScaleFactor(0.7)
                    .padding(.leading, 2)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 16, maxHeight: 16)
    }

    // MARK: - Opened day: model strips

    private func modelStrips(_ day: AirportDaysDay, grid: [Int], mode: String) -> some View {
        let consensus = mode == "worst" ? "worst" : "majority"
        return VStack(spacing: 2) {
            ForEach(AirportDaysFormat.modelRows + [consensus], id: \.self) { m in
                HStack(spacing: 6) {
                    Text(AirportDaysFormat.modeLabel(m))
                        .font(.caption2.weight(m == consensus ? .semibold : .regular))
                        .foregroundStyle(Theme.textMuted)
                        .frame(width: Self.dateWidth, alignment: .leading)
                    Text(Self.modelNote(day, mode: m))
                        .font(.caption2).foregroundStyle(Theme.textMuted)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    strip(day, grid: grid, mode: m, labels: false, outlineSelected: false)
                }
            }
        }
        .padding(.top, 2)
    }

    private static func modelNote(_ day: AirportDaysDay, mode: String) -> String {
        guard let block = day.modes[mode] else { return "no data" }
        guard let ft = block.summary?.lowestCeilingFt else { return "no ceiling" }
        return AirportDaysFormat.ceilingWithUnit(ft)
    }

    /// Same wording as the card's visibility cell (web `formatVisibility`, metric).
    static func visibilityText(_ m: Double) -> String {
        if m >= 10000 { return ">10 km" }
        return m >= 5000 ? "\(Int((m / 1000).rounded())) km" : "\(Int(m.rounded())) m"
    }
}
