package aero.flyfun.weather.data

import aero.flyfun.weather.model.AirportDaysResponse
import aero.flyfun.weather.model.AirportObservation
import aero.flyfun.weather.model.ForecastDaysResponse
import aero.flyfun.weather.model.ForecastMapResponse
import aero.flyfun.weather.model.FrequentAirportsResponse
import aero.flyfun.weather.model.HistoricalMapResponse
import aero.flyfun.weather.model.HistoricalRangeResponse
import aero.flyfun.weather.model.atmos3d.A3DRoute3D
import aero.flyfun.weather.model.atmos3d.Atmos3DManifest

/**
 * The calls the forecast and historical maps make. [ApiClient] implements it; JVM tests feed the
 * map view models canned payloads through a fake.
 */
interface MapsApi {
    suspend fun getForecastDays(): ForecastDaysResponse

    suspend fun getForecastMap(day: Int, hourUtc: Int): ForecastMapResponse

    /** One airport over every forecast day, all modes (`/maps/airport-days`, #1158): the card's Days view. */
    suspend fun getAirportDays(icao: String): AirportDaysResponse =
        throw UnsupportedOperationException("The airport Days view is online only")

    suspend fun getFrequentAirports(): FrequentAirportsResponse

    suspend fun getHistoricalRange(): HistoricalRangeResponse

    suspend fun getHistoricalMap(at: String, lead: Int): HistoricalMapResponse

    /** The latest METAR per watchlist airport now (`/maps/now`, the Now mode #1074): the historical shape, unsnapped. */
    suspend fun getNowMap(): HistoricalMapResponse

    /**
     * One airport's card on the Now mode (`/maps/now/airports/{icao}`): the briefing's airport
     * card row with no flight. Null when the server has no current METAR for it (404).
     */
    suspend fun getNowAirportCard(icao: String): AirportObservation? = null

    // 3D Synoptic view (#1088): the server's snapshot, online only.

    /** Complete 3D runs of a model (`ecmwf` / `icon`), each with its steps. */
    suspend fun getAtmos3dManifest(model: String): Atmos3DManifest =
        throw UnsupportedOperationException("3D Synoptic is online only")

    /** One step's `.a3d` bytes. */
    suspend fun getAtmos3dStep(model: String, init: String, hour: Int): ByteArray =
        throw UnsupportedOperationException("3D Synoptic is online only")

    /** The coastline, border and land-mask basemap the web scene draws (`/geo/atmos3d-basemap.json`). */
    suspend fun getAtmos3dBasemap(): String =
        throw UnsupportedOperationException("3D Synoptic is online only")

    /**
     * A flight's path on its route for the 3D view (#1089,
     * `/api/flights/{id}/packs/{ts}/route-3d`): `samples` empty (+ `note`) when the briefing has
     * no flight path. Online only.
     */
    suspend fun getRoute3d(flightId: String, timestamp: String): A3DRoute3D =
        throw UnsupportedOperationException("3D Synoptic is online only")
}
