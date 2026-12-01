// Google Identity Services (GIS) — the ONE place PRISM touches Google's browser SDK.
//
// Everything the login screen and the session layer need lives behind four functions,
// so no component carries GIS wiring of its own:
//   renderGoogleButton  — the official account-picker button (login screen)
//   silentReauth        — re-mint the id_token without interaction (Google id_tokens
//                         live ~1h; the session layer calls this before expiry so a
//                         working afternoon never sees a surprise sign-out)
//   googleSignOutHint   — drop Google's auto-select for this site on sign-out, so a
//                         shared machine cannot One-Tap the last user straight back in
//   isGoogleToken       — whether a JWT was issued by accounts.google.com

let gisLoad: Promise<void> | null = null;

function loadGis(): Promise<void> {
  if ((window as any).google?.accounts?.id) return Promise.resolve();
  if (gisLoad) return gisLoad;
  gisLoad = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = 'https://accounts.google.com/gsi/client';
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => { gisLoad = null; reject(new Error(
      'Could not load Google sign-in (accounts.google.com blocked — check ad-blockers).')); };
    document.head.appendChild(s);
  });
  return gisLoad;
}

const gis = () => (window as any).google?.accounts?.id;

export async function renderGoogleButton(
  clientId: string, el: HTMLElement, onCredential: (credential: string) => void,
): Promise<void> {
  await loadGis();
  gis().initialize({
    client_id: clientId,
    // NEVER auto-select at sign-in: a browser already signed into some personal
    // Gmail would silently become the session and be refused as unauthorized.
    // The picker makes the account an explicit choice; only the silent hourly
    // refresh auto-selects, pinned to the session's own account via login_hint.
    auto_select: false,
    callback: (r: any) => onCredential(String(r?.credential || '')),
  });
  gis().renderButton(el, { theme: 'outline', size: 'large', width: 320, text: 'continue_with' });
}

/** A fresh id_token with no user interaction (auto-select), or null if Google wants a
 *  click — the caller then simply lets the next 401 route back to the login screen. */
export async function silentReauth(clientId: string,
                                   loginHint?: string): Promise<string | null> {
  try {
    await loadGis();
  } catch {
    return null;
  }
  return new Promise((resolve) => {
    let settled = false;
    const done = (v: string | null) => { if (!settled) { settled = true; resolve(v); } };
    const timer = setTimeout(() => done(null), 8000);
    gis().initialize({
      client_id: clientId,
      auto_select: true,
      ...(loginHint ? { login_hint: loginHint } : {}),
      callback: (r: any) => { clearTimeout(timer); done(String(r?.credential || '') || null); },
    });
    gis().prompt((n: any) => {
      // Not displayed / skipped = no silent path available; give up quietly.
      if (n?.isNotDisplayed?.() || n?.isSkippedMoment?.()) { clearTimeout(timer); done(null); }
    });
  });
}

export function googleSignOutHint(): void {
  try { gis()?.disableAutoSelect(); } catch { /* GIS never loaded — nothing to drop */ }
}

export function isGoogleToken(idToken: string | undefined | null): boolean {
  try {
    const payload = JSON.parse(atob(String(idToken).split('.')[1]
      .replace(/-/g, '+').replace(/_/g, '/')));
    return String(payload.iss || '').includes('accounts.google.com');
  } catch { return false; }
}

/** Seconds until this JWT expires (negative = already expired; null = unreadable). */
export function tokenSecondsLeft(idToken: string | undefined | null): number | null {
  try {
    const payload = JSON.parse(atob(String(idToken).split('.')[1]
      .replace(/-/g, '+').replace(/_/g, '/')));
    return Number(payload.exp) - Math.floor(Date.now() / 1000);
  } catch { return null; }
}

/**
 * The Gmail read-only consent for the mailbox reader (opt-in per person). Opens
 * Google's popup with the code client; the one-time authorization CODE comes back and
 * is posted to PRISM, which exchanges it on the server with the client secret. The
 * browser never sees a Gmail token. `prompt: 'consent'` makes Google issue a refresh
 * token every time, so a reconnect after a revoke works too.
 */
export async function requestGmailCode(clientId: string, loginHint?: string): Promise<string> {
  return requestGoogleCode(clientId, 'https://www.googleapis.com/auth/gmail.readonly', loginHint);
}

/** The same consent popup for any read-only permission — Drive uses
 *  `https://www.googleapis.com/auth/drive.readonly`. */
export async function requestGoogleCode(clientId: string, scope: string, loginHint?: string): Promise<string> {
  await loadGis();
  const oauth2 = (window as any).google?.accounts?.oauth2;
  if (!oauth2?.initCodeClient) throw new Error('Google sign-in did not load the OAuth client.');
  return new Promise((resolve, reject) => {
    const client = oauth2.initCodeClient({
      client_id: clientId,
      scope,
      ux_mode: 'popup',
      select_account: false,
      ...(loginHint ? { login_hint: loginHint, hint: loginHint } : {}),
      callback: (r: any) => {
        if (r?.code) resolve(String(r.code));
        else reject(new Error(r?.error_description || r?.error || 'No code came back from Google.'));
      },
      error_callback: (e: any) => reject(new Error(e?.message || e?.type || 'The Google window was closed.')),
    });
    client.requestCode();
  });
}
