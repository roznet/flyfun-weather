/** In-page replacement for window.confirm().
 *
 *  Native confirm() is unusable for repeated actions: after a few dialogs,
 *  browsers (Chrome on iOS in particular) offer "suppress further dialogs",
 *  and once ticked confirm() returns false silently, so every guarded button
 *  (delete, bulk delete, unfollow...) does nothing until the page is reloaded
 *  (feedback #227). This modal can't be suppressed.
 *
 *  Resolves true on the confirm button (or Enter), false on Cancel, ESC,
 *  the close button or a backdrop click. */

import { escapeHtml } from '../utils';
import { t } from '../i18n/i18n';

export interface ConfirmDialogOptions {
  /** Label for the confirm button; defaults to "OK". */
  confirmLabel?: string;
  /** Style the confirm button as destructive. */
  danger?: boolean;
}

export function confirmDialog(message: string, opts: ConfirmDialogOptions = {}): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    const backdrop = document.createElement('div');
    backdrop.className = 'metric-popup-backdrop active';

    const modal = document.createElement('div');
    modal.className = 'metric-popup';
    modal.style.maxWidth = '420px';
    modal.setAttribute('role', 'alertdialog');
    modal.setAttribute('aria-modal', 'true');

    const confirmCls = opts.danger ? 'btn-danger' : 'btn-primary';
    modal.innerHTML = `
      <button class="metric-popup-close" aria-label="${escapeHtml(t('popup.close'))}">×</button>
      <p style="margin:0.25rem 1.5rem 0 0;white-space:pre-line;">${escapeHtml(message)}</p>
      <div style="margin-top:1rem;display:flex;gap:0.5rem;justify-content:flex-end;">
        <button type="button" class="btn btn-outline btn-sm confirm-dialog-cancel">
          ${escapeHtml(t('confirm.cancel'))}
        </button>
        <button type="button" class="btn ${confirmCls} btn-sm confirm-dialog-ok">
          ${escapeHtml(opts.confirmLabel ?? t('confirm.ok'))}
        </button>
      </div>
    `;

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    const finish = (result: boolean) => {
      document.removeEventListener('keydown', onKey, true);
      backdrop.remove();
      resolve(result);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        finish(false);
      } else if (e.key === 'Enter') {
        e.preventDefault();
        finish(true);
      }
    };

    modal.addEventListener('click', (e) => e.stopPropagation());
    backdrop.addEventListener('click', () => finish(false));
    modal.querySelector('.metric-popup-close')?.addEventListener('click', () => finish(false));
    modal.querySelector('.confirm-dialog-cancel')?.addEventListener('click', () => finish(false));
    modal.querySelector('.confirm-dialog-ok')?.addEventListener('click', () => finish(true));
    document.addEventListener('keydown', onKey, true);
    (modal.querySelector('.confirm-dialog-ok') as HTMLButtonElement | null)?.focus();
  });
}
