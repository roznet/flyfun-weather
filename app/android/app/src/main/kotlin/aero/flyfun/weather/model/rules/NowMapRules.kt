package aero.flyfun.weather.model.rules

import aero.flyfun.weather.model.MapViewport
import java.net.URLEncoder
import java.util.Locale
import kotlinx.serialization.Serializable

// SYNC: web/ts/visualization/now-url.ts (#796) and the layer rules of now-tab.ts (#656);
//       iOS app/flyfun-weather/flyfun-weather/Views/ForecastMap/NowMapRules.swift (#1074).
// Tests port web/tests/unit/now-layers-url.test.ts.

/** One toggleable layer of the map's Now mode (#1074), in the web's `NOW_LAYERS` order. */
@Serializable
enum class NowLayer(val token: String, val label: String) {
    AIRPORTS("airports", "Airports (METAR)"),
    RADAR("radar", "Radar"),
    SATELLITE("satellite", "Satellite infrared"),
    LIGHTNING("lightning", "Lightning"),
    CELLS("cells", "Radar cells (experimental)"),
    RAIN("rain", "Rain areas"),
}

/**
 * The Now mode's pure rules: the layer set and its `now.layers` encoding, the share URL, the web
 * viewport and the box lightning is fetched for. `NowMapViewModel` and the screen only apply them.
 */
object NowMapRules {
    /** Web `DEFAULT_NOW_LAYERS`: everything but rain areas, which would bury the cores. */
    val DEFAULT_LAYERS: Set<NowLayer> = setOf(
        NowLayer.AIRPORTS, NowLayer.RADAR, NowLayer.SATELLITE, NowLayer.LIGHTNING, NowLayer.CELLS,
    )

    /** Every layer off: a distinct token, since "" means "no key". */
    const val NONE_TOKEN = "none"

    /** Web `NOW_REFRESH_MS`: everything is refreshed every 5 min while shown. */
    const val REFRESH_INTERVAL_MS: Long = 5 * 60_000L
    /** Coming back to the mode refreshes unless it just did (web `SHOW_REFRESH_MS`). */
    const val SHOW_REFRESH_MS: Long = 60_000L
    /** Lightning follows the viewport: refetched this long after the map stops moving. */
    const val PAN_DEBOUNCE_MS: Long = 400L
    /** Web `MAX_FLASH_SPAN_DEG`: a whole-world view asks for a bounded box. */
    const val MAX_FLASH_SPAN_DEG: Double = 80.0

    /** The reflectivity source the Now mode draws (web `RADAR_SOURCE`). */
    const val RADAR_SOURCE = "opera_dbzh"

    /** Rain areas are drawn inside the cell overlay, so they need it on. */
    fun showsRain(layers: Set<NowLayer>): Boolean = NowLayer.CELLS in layers && NowLayer.RAIN in layers

    /** Enabled layers in [NowLayer] order (`none` when all are off), or "" for the default set. */
    fun encode(layers: Set<NowLayer>): String {
        if (layers == DEFAULT_LAYERS) return ""
        return explicit(layers)
    }

    /** Always spelled out (or `none`): a linked default set must stay a linked set. */
    fun explicit(layers: Set<NowLayer>): String {
        val on = NowLayer.entries.filter { it in layers }
        return if (on.isEmpty()) NONE_TOKEN else on.joinToString(",") { it.token }
    }

    /**
     * The set a `now.layers` value names, or null when it names nothing valid (absent, garbage):
     * the caller then keeps the pilot's own set. Unknown names beside known ones are dropped, so a
     * link from a build with an extra layer still opens (web `decodeNowLayers`).
     */
    fun decode(raw: String?): Set<NowLayer>? {
        if (raw == null) return null
        if (raw == NONE_TOKEN) return emptySet()
        val names = raw.split(",").map { it.trim() }.toSet()
        val layers = NowLayer.entries.filter { it.token in names }.toSet()
        return layers.ifEmpty { null }
    }

    /**
     * `https://weather.flyfun.aero/maps.html?tab=now&now.view=…&now.layers=…&now.apt=…`, the web's
     * URL shape; default layers and no airport leave their keys out.
     */
    fun shareUrl(view: MapViewport?, layers: Set<NowLayer>, airport: String?): String {
        val params = buildList {
            add("tab" to "now")
            view?.let { add("now.view" to viewToken(it)) }
            encode(layers).takeIf { it.isNotEmpty() }?.let { add("now.layers" to it) }
            airport?.takeIf { it.isNotEmpty() }?.let { add("now.apt" to it) }
        }
        return "https://weather.flyfun.aero/maps.html?" + params.joinToString("&") { (k, v) ->
            // Keep the web's readable commas (`now.layers=radar,rain`, `now.view=45.00,6.00,8`).
            "$k=" + URLEncoder.encode(v, Charsets.UTF_8.name()).replace("%2C", ",")
        }
    }

    /** The web's canonical `*.view` token (`formatMapView`, -0.00 normalised to 0.00). */
    fun viewToken(view: MapViewport): String {
        fun fix(v: Double) = if (kotlin.math.abs(v) < 0.005) 0.0 else v
        return String.format(Locale.US, "%.2f,%.2f,%d", fix(view.lat), fix(view.lon), view.zoom)
    }

    /** The visible area as the flashes endpoint's box, each side capped around its middle (web `flashBox`). */
    fun flashBox(view: LatLonBox, maxSpan: Double = MAX_FLASH_SPAN_DEG): LatLonBox {
        fun clamp(lo: Double, hi: Double): Pair<Double, Double> {
            if (hi - lo <= maxSpan) return lo to hi
            val mid = (lo + hi) / 2
            return (mid - maxSpan / 2) to (mid + maxSpan / 2)
        }
        val (south, north) = clamp(maxOf(-89.0, view.south), minOf(89.0, view.north))
        val (west, east) = clamp(view.west, view.east)
        return LatLonBox(south = south, west = west, north = north, east = east)
    }
}
