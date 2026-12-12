import { useEffect, useState } from 'preact/hooks';

import { dueForCheck, fetchLatest, reloadFresh, runningBundle, showPrompt } from './version';

/** A small bar when a newer version of the app is deployed than the one on screen. It appears only after returning to the app
 * (checked at most every few minutes), never reloads by itself, and can be dismissed until a still newer version arrives. */
export function UpdateBar() {
  const [running] = useState(() => (typeof document === 'undefined' ? undefined : runningBundle(document)));
  const [latest, setLatest] = useState<string>();
  const [dismissed, setDismissed] = useState<string>();

  useEffect(() => {
    if (!import.meta.env.PROD || !running) return undefined;  // development serves unhashed files: nothing to compare
    let last: number | undefined;  // set by a check that got an answer; the first one is due soon after the page opens
    let busy = false;
    const check = () => {
      if (document.visibilityState !== 'visible' || busy || !dueForCheck(Date.now(), last)) return;
      busy = true;
      // a changed worker file is picked up too (the browser only looks for it when a page is opened)
      void Promise.resolve(navigator.serviceWorker?.getRegistration()).then((reg) => reg?.update()).catch(() => undefined);
      void fetchLatest().then((bundle) => { if (bundle) { last = Date.now(); setLatest(bundle); } }).finally(() => { busy = false; });
    };
    // a page that stays open is checked once shortly after it opens; after that on every return to it (also from the iOS back-forward cache, or when the connection comes back)
    const first = window.setTimeout(check, 30_000);
    document.addEventListener('visibilitychange', check);
    window.addEventListener('pageshow', check);
    window.addEventListener('online', check);
    return () => {
      window.clearTimeout(first);
      document.removeEventListener('visibilitychange', check);
      window.removeEventListener('pageshow', check);
      window.removeEventListener('online', check);
    };
  }, [running]);

  if (!latest || !showPrompt(running, latest, dismissed)) return null;
  return (
    <div class="update" role="status">
      <span>New version available</span>
      <button type="button" class="btn" onClick={() => { void reloadFresh({ caches: 'caches' in window ? window.caches : undefined, reload: () => location.reload() }); }}>Reload</button>
      <button type="button" class="ib" aria-label="Dismiss" onClick={() => setDismissed(latest)}>×</button>
    </div>
  );
}
