/** DOM rendering for the trip page (#602).
 *
 * Progressive depth: the chain strip at the top says what the trip is, the
 * deterministic callout says which leg decides it, and the per-leg rows carry
 * the substance. Two things this page must never do, both load-bearing:
 *
 * 1. **Print a verdict for the trip.** A trip has no colour; only its legs do.
 *    The page ranks and directs attention.
 * 2. **Fold a long-range outlook into a traffic light.** They are mutually
 *    exclusive by design — an outlook is a tendency, not a verdict — so a
 *    beyond-horizon leg renders with its own soft badge and is reported
 *    separately from the chain status.
 */

import type {
  TripAiSummary,
} from '../adapters/trips-adapter';
import type { RefreshEntry } from '../adapters/api-adapter';
import type { TripLeg, TripResponse, TripSummary } from '../store/types';
import { $, escapeHtml, formatDate } from '../utils';
import { t, getDateLocale } from '../i18n/i18n';
import { assessmentClass, outlookClass } from '../helpers/assessment-badges';
import { legRefreshButton, tripRunMessage } from '../helpers/trip-leg-refresh';
import { tripHeading } from '../helpers/trip-heading';
import { confirmDialog } from '../components/confirm-dialog';

/** The badge for one leg — traffic light, soft outlook, or a neutral state. */
function legBadge(leg: TripLeg): string {
  if (leg.grade_kind === 'outlook') {
    const cls = outlookClass(leg.outlook);
    const label = t(`outlook.${(leg.outlook || '').toLowerCase()}`);
    return `<span class="badge badge-outlook ${cls}">${escapeHtml(label)}</span>`;
  }
  if (leg.grade_kind === 'pending_coverage') {
    return `<span class="badge badge-pending">${escapeHtml(t('flights.pendingTitle'))}</span>`;
  }
  if (leg.grade_kind === 'needs_briefing') {
    return `<span class="badge badge-none">${escapeHtml(t('trips.needsBriefing'))}</span>`;
  }
  return `<span class="badge ${assessmentClass(leg.assessment)}">${escapeHtml(leg.assessment || '—')}</span>`;
}

function legStateBadge(leg: TripLeg): string {
  if (leg.state === 'flown') {
    return `<span class="badge badge-past">${escapeHtml(t('trips.flown'))}</span> `;
  }
  if (leg.state === 'cancelled') {
    return `<span class="badge badge-past">${escapeHtml(t('trips.cancelled'))}</span> `;
  }
  return '';
}

function formatUtc(iso: string): string {
  return new Date(iso).toLocaleString(getDateLocale(), {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
    timeZone: 'UTC',
  });
}

/**
 * Chain strip — one tile per leg, left to right, flown legs greyed, ground gaps
 * labelled between them. Making the shrinking scope literally visible is the
 * point: the greyed tiles are the legs that no longer matter.
 */
export function renderChainStrip(summary: TripSummary): void {
  const el = $('trip-chain-strip');
  if (!el) return;
  const tiles: string[] = [];
  summary.legs.forEach((leg, index) => {
    if (index > 0 && leg.gap_hours_before != null) {
      const label = leg.same_sortie_as_previous
        ? t('trips.sameSortie')
        : t('trips.gapNights', { hours: Math.round(leg.gap_hours_before) });
      tiles.push(`<span class="trip-gap" title="${escapeHtml(label)}">${escapeHtml(label)}</span>`);
    }
    const binding = leg.flight_id === summary.binding_leg_id ? ' trip-tile-binding' : '';
    const flown = leg.state === 'remaining' ? '' : ' trip-tile-flown';
    tiles.push(`
      <a class="trip-tile${binding}${flown}" href="/briefing.html?flight=${encodeURIComponent(leg.flight_id)}">
        <span class="trip-tile-label">${escapeHtml(leg.label)}</span>
        <span class="trip-tile-date">${escapeHtml(formatUtc(leg.departure_time))}Z</span>
        <span class="trip-tile-badge">${legBadge(leg)}</span>
      </a>`);
  });
  el.innerHTML = `<div class="trip-strip">${tiles.join('')}</div>`;
}

/**
 * The deterministic binding-constraint callout. One sentence, computed on the
 * server so web, iOS, the notification and the AI guardrail can never disagree
 * about which leg decides the trip.
 */
export function renderCallout(summary: TripSummary): void {
  const el = $('trip-callout');
  if (!el) return;
  const decidable = summary.decidable_from
    ? `<div class="trip-ripeness">${escapeHtml(t('trips.decidableFrom', { date: formatDate(summary.decidable_from) }))}</div>`
    : '';
  el.innerHTML = `
    <div class="trip-callout">
      <div class="trip-callout-label">${escapeHtml(t('trips.headline'))}</div>
      <p class="trip-callout-text">${escapeHtml(summary.headline)}</p>
      ${decidable}
    </div>
  `;
}

/** The AI paragraph, or the reason there isn't one. Secondary by design. */
export function renderAiSummary(ai: TripAiSummary | null): void {
  const section = $('trip-ai-section');
  const heading = $('trip-ai-heading');
  const body = $('trip-ai');
  if (!section || !body || !heading) return;
  heading.textContent = t('trips.aiSummary');
  if (ai?.text) {
    section.style.display = '';
    body.innerHTML = `<p class="trip-ai-text">${escapeHtml(ai.text)}</p>`;
    return;
  }
  if (ai?.unavailable_reason === 'ai_disabled') {
    // Worth saying out loud rather than silently omitting: the pilot turned it
    // off on a leg, and the trip inheriting that is the intended behaviour.
    section.style.display = '';
    body.innerHTML = `<p class="muted">${escapeHtml(t('trips.aiDisabled'))}</p>`;
    return;
  }
  if (ai?.unavailable_reason === 'limit_reached') {
    section.style.display = '';
    body.innerHTML = `<p class="muted">${escapeHtml(t('trips.aiLimitReached'))}</p>`;
    return;
  }
  section.style.display = 'none';
}

/** Soft continuity warnings — never a block; pilots reposition. */
export function renderContinuity(summary: TripSummary): void {
  const el = $('trip-continuity');
  if (!el) return;
  if (summary.continuity_warnings.length === 0) {
    el.innerHTML = '';
    return;
  }
  const items = summary.continuity_warnings.map(w =>
    `<li>${escapeHtml(t('trips.continuityWarning', { arrives: w.arrives, departs: w.departs }))}</li>`,
  ).join('');
  el.innerHTML = `<div class="trip-continuity-warning"><ul>${items}</ul></div>`;
}

export interface LegRowHandlers {
  onRemoveLeg: (flightId: string) => void;
  onRefreshLeg: (flightId: string) => void;
}

/** Per-leg "refreshing"/"queued" badge, for a refresh started anywhere.
 *
 * A leg can be refreshed from its row here, its briefing page, a Siri intent,
 * the scheduler or MCP — none of which opens a trip run. Reporting only
 * `trip.refresh` left those invisible on this page.
 */
function legRefreshBadge(entry: RefreshEntry | undefined): string {
  if (!entry) return '';
  const label = entry.status === 'queued'
    ? t('flights.queuedBadge') : t('flights.refreshingBadge');
  const spinner = entry.status === 'refreshing' ? '<span class="dots-spinner"></span>' : '';
  return `<span class="badge badge-refreshing">${escapeHtml(label)}${spinner}</span> `;
}

/**
 * Per-leg detail rows. Each carries the two links out — Briefing and Edit —
 * as explicit controls rather than a click-the-card affordance: getting from
 * the trip to one leg's full detail is the main navigation this page exists to
 * serve.
 *
 * Remaining legs also get **Refresh leg**: on the day, the next leg wants
 * several refreshes and the rest of the chain none, so refreshing only the
 * trip wasted a digest per leg. Off while a trip run is in flight (`tripBusy`) —
 * the server would refuse a leg the driver owns. `notices` carries the reason a
 * click did nothing (no new model data yet), which would otherwise read as a
 * button that is broken.
 */
export function renderLegs(
  summary: TripSummary,
  handlers: LegRowHandlers,
  activeRefreshes: Record<string, RefreshEntry> = {},
  tripBusy = false,
  notices: Record<string, string> = {},
  /** Owner-only actions (refresh, edit, unlink) are left off for a viewer.
   *  Not merely disabled: a control a recipient can never use is clutter, and
   *  every one of them 404s server-side anyway. */
  isOwner = true,
): void {
  const heading = $('trip-legs-heading');
  if (heading) heading.textContent = t('trips.legs');
  const el = $('trip-legs');
  if (!el) return;

  if (summary.legs.length === 0) {
    // Not `trips.notFound` — that string is for a trip container that does not
    // exist, which is a 404 handled before we ever render. A trip that loads
    // with no legs is a different (and currently unreachable, since empty trips
    // are pruned server-side) state, and saying "not found" about a trip the
    // user is looking at would be actively misleading if pruning ever slips.
    el.innerHTML = `<p class="muted">${escapeHtml(t('trips.noLegs'))}</p>`;
    return;
  }

  el.innerHTML = summary.legs.map((leg) => {
    const binding = leg.flight_id === summary.binding_leg_id ? ' trip-leg-binding' : '';
    const flown = leg.state === 'remaining' ? '' : ' trip-leg-flown';
    // days_out sits beside the badge so the confidence behind a grade is
    // legible without a click — a D-7 amber and a D-1 amber are not the
    // same claim.
    const days = leg.days_out != null
      ? `<span class="pack-info">D-${leg.days_out}</span>` : '';
    const freshness = leg.fetch_timestamp
      ? `<span class="pack-info">${escapeHtml(formatUtc(leg.fetch_timestamp))} UTC</span>`
      : '';
    const chips = (leg.advisory_summary?.top ?? []).map(chip =>
      `<span class="badge ${chip.status === 'RED' ? 'badge-red' : 'badge-amber'}">${escapeHtml(chip.name)}</span>`,
    ).join(' ');
    const duration = leg.duration_hours
      ? `<span class="pack-info">${leg.duration_hours.toFixed(1)} h</span>` : '';
    const refresh = legRefreshButton(leg, tripBusy, activeRefreshes[leg.flight_id]);
    const refreshBtn = isOwner && refresh.visible
      ? `<button type="button" class="btn btn-secondary btn-sm btn-refresh-leg" data-id="${escapeHtml(leg.flight_id)}" title="${escapeHtml(t('trips.refreshLegTitle'))}"${refresh.enabled ? '' : ' disabled'}>${escapeHtml(t('trips.btnRefreshLeg'))}</button>`
      : '';
    const notice = notices[leg.flight_id]
      ? `<div class="trip-leg-notice muted">${escapeHtml(notices[leg.flight_id])}</div>` : '';
    return `
      <div class="trip-leg-row${binding}${flown}" data-flight-id="${escapeHtml(leg.flight_id)}">
        <div class="trip-leg-main">
          <div class="trip-leg-head">
            ${legStateBadge(leg)}<span class="flight-route">${escapeHtml(leg.label)}</span>
            <span class="flight-date">${escapeHtml(formatUtc(leg.departure_time))}Z</span>
            ${duration}
          </div>
          <div class="trip-leg-status">${legRefreshBadge(activeRefreshes[leg.flight_id])}${legBadge(leg)} ${days} ${freshness}</div>
          <div class="trip-leg-chips">${chips}</div>
          ${notice}
        </div>
        <div class="trip-leg-actions">
          <a class="btn btn-primary btn-sm" href="/briefing.html?flight=${encodeURIComponent(leg.flight_id)}">${escapeHtml(t('trips.btnBriefing'))}</a>
          ${refreshBtn}
          ${isOwner ? `<a class="btn btn-secondary btn-sm" href="/flight.html?id=${encodeURIComponent(leg.flight_id)}">${escapeHtml(t('trips.btnEdit'))}</a>` : ''}
          ${isOwner ? `<button type="button" class="btn btn-outline btn-sm btn-remove-leg" data-id="${escapeHtml(leg.flight_id)}">${escapeHtml(t('trips.btnRemove'))}</button>` : ''}
        </div>
      </div>`;
  }).join('');

  el.querySelectorAll<HTMLButtonElement>('.btn-refresh-leg').forEach((btn) => {
    btn.addEventListener('click', () => {
      // Off at once: the queued badge only arrives with the next paint, and a
      // second click in between would just earn a duplicate-refresh error.
      btn.disabled = true;
      handlers.onRefreshLeg(btn.dataset.id!);
    });
  });

  el.querySelectorAll('.btn-remove-leg').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const id = (btn as HTMLElement).dataset.id!;
      if (await confirmDialog(t('trips.removeConfirm', { count: 1 }))) handlers.onRemoveLeg(id);
    });
  });
}

export interface ControlHandlers {
  onRefresh: () => void;
  onRename: (name: string) => void;
  onToggleAutoRefresh: (value: boolean) => void;
  onDelete: () => void;
  onShare: () => void;
}

export interface ViewerHandlers {
  onFollow: () => void;
  onUnfollow: () => void;
}

/** The recipient's controls on a shared trip.
 *
 * Deliberately one action. Everything on the owner's bar (refresh, rename,
 * delete, auto-refresh) is theirs alone — refresh most of all, since it spends
 * the owner's money against the owner's queue — so the viewer gets the one
 * thing that is genuinely theirs: keep these flights, or let them go.
 */
export function renderViewerControls(
  trip: TripResponse, handlers: ViewerHandlers,
): void {
  const el = $('trip-controls');
  if (!el) return;
  const legs = trip.summary.total_legs;
  const followed = trip.is_subscribed;
  el.innerHTML = `
    <div class="trip-controls">
      <button type="button" class="btn ${followed ? 'btn-outline' : 'btn-primary'} btn-trip-follow">
        ${escapeHtml(followed ? t('trips.btnUnfollow') : t('trips.btnFollow'))}
      </button>
      ${followed ? `<span class="muted">${escapeHtml(t('trips.followed', { count: legs }))}</span>` : ''}
    </div>
    <div class="trip-viewer-note muted">${escapeHtml(t('trips.viewerNote'))}</div>
  `;
  el.querySelector('.btn-trip-follow')?.addEventListener('click', async () => {
    if (!followed) {
      handlers.onFollow();
    } else if (await confirmDialog(t('trips.unfollowConfirm'))) {
      handlers.onUnfollow();
    }
  });
}

/** "Shared by Alice Pilot" — the sibling of the shared-flight line, so a
 *  recipient is never left guessing whose trip they are looking at. */
export function renderSharedBy(trip: TripResponse): void {
  const el = $('trip-shared-by');
  if (!el) return;
  if (trip.role !== 'viewer') {
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }
  el.style.display = '';
  const owner = trip.owner_display_name;
  el.innerHTML = `<span class="muted">${escapeHtml(
    owner ? t('trips.sharedBy', { owner }) : t('trips.sharedByUnknown'),
  )}</span>`;
}

/** Trip-level controls, including the single "Refresh trip" button. */
export function renderControls(trip: TripResponse, handlers: ControlHandlers): void {
  const el = $('trip-controls');
  if (!el) return;
  const busy = trip.refresh?.active === true;
  const runMessage = tripRunMessage(trip.refresh, trip.summary.legs);
  const progress = runMessage
    ? `<div class="trip-refresh-progress">${escapeHtml(runMessage)}</div>` : '';
  el.innerHTML = `
    <div class="trip-controls">
      <button type="button" class="btn btn-primary btn-trip-refresh" ${busy ? 'disabled' : ''}>
        ${escapeHtml(busy ? t('trips.refreshing') : t('trips.refreshBtn'))}
      </button>
      <label class="trip-auto-refresh">
        <input type="checkbox" class="trip-auto-refresh-toggle" ${trip.auto_refresh ? 'checked' : ''}>
        ${escapeHtml(t('trips.autoRefresh'))}
      </label>
      <button type="button" class="btn btn-secondary btn-trip-share"
        title="${escapeHtml(trip.is_shareable ? t('trips.shareTitle') : t('trips.shareBlockedHint'))}"
        ${trip.is_shareable ? '' : 'disabled'}>${escapeHtml(t('trips.share'))}</button>
      <button type="button" class="btn btn-secondary btn-trip-rename">${escapeHtml(t('trips.btnRename'))}</button>
      <button type="button" class="btn btn-danger btn-trip-delete">${escapeHtml(t('trips.btnDelete'))}</button>
    </div>
    ${progress}
    ${trip.is_shareable ? '' : `<div class="trip-share-blocked muted">${escapeHtml(t('trips.shareBlocked'))}</div>`}
  `;

  el.querySelector('.btn-trip-refresh')?.addEventListener('click', () => handlers.onRefresh());
  el.querySelector('.btn-trip-share')?.addEventListener('click', () => handlers.onShare());
  el.querySelector('.trip-auto-refresh-toggle')?.addEventListener('change', (ev) => {
    handlers.onToggleAutoRefresh((ev.target as HTMLInputElement).checked);
  });
  el.querySelector('.btn-trip-rename')?.addEventListener('click', () => {
    // An empty answer clears the name and the trip goes back to its chain
    // (#728); only Cancel (null) leaves it as it was.
    const name = prompt(t('trips.renamePrompt'), trip.name);
    if (name != null && name.trim() !== trip.name) handlers.onRename(name.trim());
  });
  el.querySelector('.btn-trip-delete')?.addEventListener('click', async () => {
    // The confirm spells out that the flights survive — this deletes a
    // container, not the (expensive) briefings underneath it.
    if (await confirmDialog(t('trips.deleteConfirm'), { danger: true, confirmLabel: t('confirm.delete') })) handlers.onDelete();
  });
}

export function renderHeader(trip: TripResponse): void {
  const el = $('trip-header');
  if (!el) return;
  const heading = tripHeading(trip);
  el.innerHTML = `
    <h1 class="trip-title">${escapeHtml(heading.title)}</h1>
    ${heading.subtitle ? `<div class="trip-subtitle">${escapeHtml(heading.subtitle)}</div>` : ''}
  `;
  document.title = `Flyfun Weather — ${trip.display_name || heading.title}`;
}

export function renderError(message: string | null): void {
  const el = $('error-message');
  if (!el) return;
  el.textContent = message || '';
  el.style.display = message ? 'block' : 'none';
}

export function renderLoading(loading: boolean): void {
  const spinner = $('loading-spinner');
  if (spinner) spinner.style.display = loading ? 'block' : 'none';
}
