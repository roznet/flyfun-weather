package aero.flyfun.weather.model

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/**
 * The app's "now" for what the flight list, briefing, Observed tab and route map say about time:
 * ages ("12 min ago"), staleness, the live-observation window. Mirrors iOS `AppClock`.
 *
 * It is the device clock. The one exception is the mock app's live showcase (`ShowcaseFixture`,
 * Play Store screenshots, debug UI-test launches only), which pins it just after the flight tick
 * it replays, so a recorded in-flight moment reads as it did then. Plumbing (caches, the tracking
 * service, retry cooldowns) keeps `System.currentTimeMillis()`.
 */
object AppClock {
    /** Milliseconds added to the device clock; 0 outside the live showcase. Set once at launch. */
    @Volatile
    var offsetMs: Long = 0L
        private set

    fun nowMs(): Long = System.currentTimeMillis() + offsetMs

    fun instant(): Instant = Instant.ofEpochMilli(nowMs())

    /** Today in the device's time zone, as `LocalDate.now()`. */
    fun today(): LocalDate = instant().atZone(ZoneId.systemDefault()).toLocalDate()

    /** Make [nowMs] read [epochMs] at this instant, ticking on from there (showcase only). */
    fun pin(epochMs: Long) {
        offsetMs = epochMs - System.currentTimeMillis()
    }
}
