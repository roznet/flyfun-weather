package aero.flyfun.weather.model.atmos3d

import aero.flyfun.weather.model.ForecastDayEntry
import aero.flyfun.weather.model.ForecastMapResponse
import aero.flyfun.weather.model.IsoTime
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import java.text.NumberFormat
import java.time.Instant
import java.time.ZoneOffset
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToInt

/*
 * Legend, run details and airport dots of the 3D Synoptic view (#1088): the web's `legend.ts`
 * and `airports.ts` as plain text, one legend line per mark stating the rule that drew it.
 */

data class A3DLegendItem(val swatches: List<Int>, val title: String, val text: String)

object A3DLegend {
    /** The seasonal visitor's line (#1111), shown only on the steps it flies on. */
    fun seasonalItem(): A3DLegendItem = A3DLegendItem(
        emptyList(), "🎅 Seasonal visitor",
        "24 and 25 December only, not weather: he flies a random path above all the weather drawn " +
            "and turns back at the edge of the data. The 🎅 switch in Layers hides him.",
    )

    /** "Sat 12 Dec 12Z" in UTC. */
    fun fmtUtc(iso: String): String {
        val ms = IsoTime.parseEpochMs(iso) ?: return iso
        val d = Instant.ofEpochMilli(ms).atZone(ZoneOffset.UTC)
        val day = d.dayOfWeek.getDisplayName(java.time.format.TextStyle.SHORT, Locale.UK)
        val mon = d.month.getDisplayName(java.time.format.TextStyle.SHORT, Locale.UK)
        return "$day ${d.dayOfMonth} $mon ${"%02d".format(d.hour)}Z"
    }

    /** Notes that change what the scene means (web `stampHtml`): empty = no box. */
    fun notes(h: A3DHeader, airportSlot: String?): List<String> {
        val out = ArrayList<String>()
        if (airportSlot != null) out += "Airports from the nearest forecast hour, ${fmtUtc(airportSlot)}."
        if (h.fronts?.status != "ok") out += "Fronts unavailable for this run."
        if ((h.provenance["wide_msl"] as? JsonPrimitive)?.content == "ecpds-europe+nordic") {
            out += "Wide pressure frame unavailable: isobars stop at the Europe and Nordic grids."
        }
        return out
    }

    /** The "Run details" lines (web `runDetailsHtml`). */
    fun runDetails(
        h: A3DHeader,
        settings: A3DSettings,
        puffs: Int,
        airportCount: Int,
        airportNote: String?,
        airportSlot: String?,
        fps: Int?,
    ): List<String> {
        val nFronts = h.fronts?.levels?.values?.sumOf { it.size } ?: 0
        val model = if (h.model == "icon") "ICON-EU" else "ECMWF"
        val ap = when {
            airportNote == "loading" -> "Airports loading…"
            airportNote != null -> "Airports: none, $airportNote."
            else -> "$airportCount airports" + (airportSlot?.let { " at ${fmtUtc(it)}, the nearest forecast-map hour" } ?: "")
        }
        val rows = mutableListOf(
            "$model run ${fmtUtc(h.init)} · valid ${fmtUtc(h.valid)} (+${h.step} h)",
            "Vertical ×${settings.vex}",
            "${NumberFormat.getIntegerInstance(Locale.UK).format(puffs)} cloud cells ≥ ${settings.cloudMin} %",
            "${h.towers.size} convective columns",
            if (h.fronts?.status == "ok") "$nFronts front lines (${h.fronts.gate} gate)" else "Fronts unavailable for this run",
            A3DSettings.windLabel(settings.wind),
            ap,
        )
        if (h.step == 0) rows += "No precipitation rate at +0 h."
        if (fps != null && fps > 0) rows += "$fps fps"
        return rows
    }

    /** One line per mark, stating its rule (web `legendHtml`). */
    /** [model] names the model when no step is drawn (a switch to a model with no step there). */
    fun items(h: A3DHeader?, s: A3DSettings, model: String? = null): List<A3DLegendItem> {
        val minTop = (h?.rules?.get("column_min_top_ft") as? JsonPrimitive)?.doubleOrNull ?: 18000.0
        val gate = h?.fronts?.gate ?: "default"
        val icon = (h?.model ?: model) == "icon"
        val m = if (icon) "ICON-EU" else "ECMWF"
        // ICON carries the proxy since #1100 (model-level cloud water); a step built without it
        // says so (`rules.icing_proxy: false`), as does nothing drawn for ICON.
        val noProxy = icon && (h == null || (h.rules["icing_proxy"] as? JsonPrimitive)?.booleanOrNull == false)
        val icing = if (noProxy) {
            "Not available for ICON-EU at this step: it was built without ICON's cloud water, so cloud phase comes " +
                "from temperature alone (liquid above 0 °C, ice below −20 °C, mixed between), which would mark " +
                "nearly all mid-level cloud, and no cell is tinted. Switch to ECMWF for the proxy; the graded icing " +
                "card on the route stays the authority."
        } else {
            "Cloud cell between 0 and −20 °C holding liquid water (liquid or mixed phase)" +
                (if (icon) ", from ICON-EU model-level cloud water" else "") +
                ". A proxy only: the graded icing card on the route stays the authority."
        }
        val nCloud = (h?.levels?.size ?: 10) + (h?.cloudLevels?.size ?: 0)
        val shade = if (h?.rules?.containsKey("shade") == true) {
            " Grey: darker the more cloud water and ice lies above the puff, between it and the sun, so deep fronts " +
                "and showers show grey cores and bases while their tops and thin layers stay white" +
                (if (icon) " (ICON-EU counts cloud up to about 300 hPa only)." else ".")
        } else {
            " Grey by height (darker low, lit high)."
        }
        return listOf(
            A3DLegendItem(
                listOf(0x34505f, 0x5f6b52, 0x7d7356), "Ground",
                "ECMWF 0.25° Europe grid (35–59.5°N, 17.5°W–39.5°E) sampled from $m, raised by the model's own ground " +
                    "(z at surface pressure); sea slate blue, land sage turning tan then grey with the model's height. " +
                    "The darker frame around it carries pressure only (35–72°N, 45°W–40°E). Land, coastlines and " +
                    "borders: Natural Earth 50 m.",
            ),
            A3DLegendItem(
                listOf(0x2d8a4e, 0x2563eb, 0xc0392b, 0x8e24aa), "Airports",
                "Our monitored airports, ECMWF flight category (VFR / MVFR / IFR / LIFR) from the forecast map at this " +
                    "valid time, or at the map's nearest sample hour (within 6 h) when it has none at this time, as the " +
                    "note over the scene then says. Tap a dot for ceiling and visibility.",
            ),
            A3DLegendItem(
                emptyList(), "Isobars and H / L",
                "Light lines: $m msl every 4 hPa. H / L: extremum of smoothed msl closed by a 250 km ring (≥ 1 hPa) or a " +
                    "450 km ring (≥ 2 hPa); on the frame edge it says \"centre outside\".",
            ),
            A3DLegendItem(
                listOf(0x4d8bff, 0xe0262e, 0x9b4dca), "Fronts",
                "Hewson $gate gate on $m at 925 (thick, with symbols), 850 and 700 hPa (thin), each at its level's " +
                    "height, the same lines as the 2D Synoptic overlay. Band (translucent, lighter top edge): joined where " +
                    "the next level's line of the same type lies within 300 km, so the front's slope shows; gaps left " +
                    "open. Symbols only where the matched upper line gives the cold side. Fronts are drawn over cloud; " +
                    "terrain and CBs still hide them.",
            ),
            A3DLegendItem(
                emptyList(), "Cloud puff",
                "$m cloud fraction cc ≥ ${s.cloudMin} % in a 0.25° cell at one of $nCloud pressure levels (1000–200 hPa), at " +
                    "the level's height; a cell whose level lies under the model's ground is drawn just above the ground, " +
                    "one puff per column. Size and opacity by aviation cover: FEW (< 38 %) faint, SCT (38–62 %) small " +
                    "separate puffs, BKN (63–87 %) large puffs merging with gaps, OVC (≥ 88 %) fusing into a near-solid " +
                    "deck. Over ${NumberFormat.getIntegerInstance(Locale.UK).format(A3DStyle.MAX_PUFFS)} puffs, neighbouring " +
                    "cells of a level merge into fewer, larger puffs (cloud above FL100 first); none are dropped." + shade +
                    " \"Show cells\" draws the raw boxes instead.",
            ),
            A3DLegendItem(
                listOf(0x959ba1, 0x6f767d, 0x474e56), "Convection column (CB)",
                "A stylised cumulonimbus, solid grey (dark base, lit top) from cloud base to top with the anvil spread " +
                    "downwind at 300 hPa and its shadow on the ground. Lighter for a weak column (most-unstable CAPE " +
                    "under 300 J/kg and no lightning: cold-air winter showers), darker for moderate (300–999 J/kg, or any " +
                    "ECMWF lightning), darkest for strong (≥ 1000 J/kg), on the briefing's CAPE ladder" +
                    (if (icon) " (ICON-EU columns carry no CAPE or lightning: one neutral grey)" else "") +
                    ". Flickering inside: ECMWF's lightning forecast (flash density) is above zero in the column's area; " +
                    "more frequent flashes for a higher density. The label gives the top. Drawn for cells where " +
                    "convective rain exceeds the briefing's firing rate (0.1 mm/h), grouped; drawn only when the highest " +
                    "top (hcct) reaches FL${(minTop / 100).roundToInt()}; base cbh, anvil downwind at 300 hPa. Means " +
                    "\"deep convection signalled\", not a storm cell.",
            ),
            A3DLegendItem(
                emptyList(), "Wind",
                "Particles moved by $m u/v at the chosen pressure level, drawn at its height. The flight level shown is " +
                    "that level's pressure altitude (1013.25 hPa datum), the same every day; its true altitude varies " +
                    "with the weather. Speed scaled for display.",
            ),
            A3DLegendItem(
                listOf(A3DStyle.FREEZING_HEX, A3DStyle.M10_HEX), "0 °C and −10 °C levels",
                "deg0l and degm10l, both in metres above the sea, on the model's ground.",
            ),
            A3DLegendItem(listOf(0x8cc7f8), "Icing proxy", icing),
            A3DLegendItem(
                listOf(0x4f8fe6, 0xffffff, 0xb6d6f2, 0xff3b8a, 0xc58cff), "Precip",
                "Streaks where the rate over the last step reaches 0.5 mm/h, from the lowest cloud level to the " +
                    "ground; colour by ptype: rain (blue), snow (white), wet snow / mix (pale blue), freezing (pink), " +
                    "ice pellets (violet).",
            ),
            A3DLegendItem(
                emptyList(), "Pressure dip (exaggerated)",
                "The ground sinks below 1013 hPa and rises above it, so lows sit in hollows (at ×60, 1 hPa ≈ 230 m of " +
                    "drawn height). Never a height; everything else is drawn on the dipped ground. The ground is shaded " +
                    "by slope (light from the north-west), so hollows and mountains read as relief.",
            ),
        )
    }

    // --- Airports (web airports.ts) ----------------------------------------------------------

    const val AIRPORT_MODEL = "ecmwf"

    /** Most hours between a valid time and the map hour drawn for it. */
    const val MAX_SLOT_GAP_H = 6

    sealed interface MapSlot {
        data class Slot(val day: Int, val hour: Int, val slotMs: Long) : MapSlot
        data class None(val reason: String) : MapSlot
    }

    /**
     * The forecast-map (day, hour) nearest to a valid time among the hours the map offers with
     * ECMWF, or why there is none within [MAX_SLOT_GAP_H]. On a tie the earlier hour wins.
     */
    fun nearestMapSlot(validMs: Long, nowMs: Long, days: List<ForecastDayEntry>?): MapSlot {
        val today = (nowMs / 86_400_000L) * 86_400_000L
        var best: MapSlot.Slot? = null
        var bestGap = Long.MAX_VALUE
        for (d in days.orEmpty()) {
            if (!d.available || d.day < 0 || AIRPORT_MODEL !in d.models) continue
            for (hour in d.hours) {
                val slotMs = today + d.day * 86_400_000L + hour * 3_600_000L
                val gap = abs(slotMs - validMs)
                if (best == null || gap < bestGap || (gap == bestGap && slotMs < best.slotMs)) {
                    best = MapSlot.Slot(d.day, hour, slotMs)
                    bestGap = gap
                }
            }
        }
        if (best == null) return MapSlot.None("the forecast map has no ECMWF data")
        if (bestGap > MAX_SLOT_GAP_H * 3_600_000L) return MapSlot.None("the forecast map has no ECMWF hour within $MAX_SLOT_GAP_H h")
        return best
    }

    /** ECMWF dots from a forecast-map answer; rows whose ECMWF values are all null are left out. */
    fun airportDots(resp: ForecastMapResponse): List<A3DAirportDot> = resp.airports.mapNotNull { a ->
        val m = a.models[AIRPORT_MODEL] ?: return@mapNotNull null
        val cat = m.flightCategory ?: return@mapNotNull null
        val hasData = m.ceilingFt != null || m.visibilityM != null || m.cloudCoverPct != null ||
            m.temperatureC != null || m.windSpeedKt != null
        if (!hasData) null else A3DAirportDot(a.icao, a.lat, a.lon, cat, m.ceilingFt, m.visibilityM)
    }

    /** The answer is for exactly this map hour (the endpoint snaps hours). */
    fun responseMatches(resp: ForecastMapResponse, slotMs: Long): Boolean = IsoTime.parseEpochMs(resp.forecastTime) == slotMs

    /** "EGLL · MVFR · ceiling 1,100 ft · vis 6 km (ECMWF)", with the borrowed map hour: "(ECMWF 18Z)". */
    fun airportTip(a: A3DAirportDot, borrowedHour: Int? = null): String {
        val ceil = a.ceilingFt?.let { "${NumberFormat.getIntegerInstance(Locale.UK).format(it.roundToInt())} ft" } ?: "none"
        val vis = a.visibilityM?.let {
            if (it < 5000) "%.1f km".format(Locale.UK, it / 1000) else "${(it / 1000).roundToInt()} km"
        } ?: "n/a"
        val hour = borrowedHour?.let { " %02dZ".format(it) } ?: ""
        return "${a.icao} · ${a.category} · ceiling $ceil · vis $vis (ECMWF$hour)"
    }
}
