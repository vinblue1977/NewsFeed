/* Telling a running page that a newer version is deployed.
 *
 * The service worker (public/sw.js) already skips waiting and claims its pages, and its own file only changes when VERSION is
 * bumped, so a new deploy never shows up as a "waiting" worker. What goes stale is the page itself: an installed home-screen app
 * can sit in the background for days on the bundle it started with. So the check is: which bundle does the deployed index.html
 * load, and is it the one this page is running? Nothing here reloads anything: that only happens when the person taps. */

/** How often a return to the app may check: the page is two kilobytes, but there is no reason to ask on every glance. */
export const CHECK_GAP_MS = 5 * 60_000;

/** The entry script of an index.html: the `<script type="module" src="...">`, not a preload link for a lazy chunk. */
export function bundleIn(html: string): string | undefined {
  for (const tag of html.match(/<script\b[^>]*>/gi) ?? []) {
    if (!/\btype=["']?module\b/i.test(tag)) continue;
    const src = /\ssrc=["']?([^"'\s>]+)/i.exec(tag);
    if (src?.[1]) return src[1];
  }
  return undefined;
}

/** The entry script this page was started with. Undefined in development, where it is not a hashed file. */
export function runningBundle(doc: Pick<Document, 'querySelector'>): string | undefined {
  const src = doc.querySelector('script[type="module"][src]')?.getAttribute('src');
  return src && /\/assets\//.test(src) ? src : undefined;
}

/** Whether the deployed bundle is a different one from the running one. Unknown on either side means no. */
export function updateAvailable(running: string | undefined, latest: string | undefined): boolean {
  return running !== undefined && latest !== undefined && running !== latest;
}

/** Whether to show the prompt: an update exists and the person has not dismissed this very version. A newer deploy asks again. */
export function showPrompt(running: string | undefined, latest: string | undefined, dismissed: string | undefined): boolean {
  return updateAvailable(running, latest) && latest !== dismissed;
}

/** Whether enough time has passed since the last check. A clock that went backwards allows one. */
export function dueForCheck(now: number, last: number | undefined, gap: number = CHECK_GAP_MS): boolean {
  return last === undefined || now < last || now - last >= gap;
}

/** The bundle the server would send right now. Never from the browser's own copy; undefined when offline or on any error. */
export async function fetchLatest(fetchFn: typeof fetch = fetch): Promise<string | undefined> {
  try {
    const response = await fetchFn('/index.html', { cache: 'no-store' });
    if (!response.ok) return undefined;
    return bundleIn(await response.text());
  } catch {
    return undefined;
  }
}

/** The page copies the service worker keeps (sw.js: `news-pages-<version>`). */
const PAGES_PREFIX = 'news-pages-';

/** A reload that cannot come back with the old page: the worker answers a slow or failed request for the page with its kept
 * copy, so that copy is dropped first and the reload has to go to the network. */
export async function reloadFresh(deps: { caches?: Pick<CacheStorage, 'keys' | 'delete'>; reload: () => void }): Promise<void> {
  try {
    const names = (await deps.caches?.keys()) ?? [];
    await Promise.all(names.filter((n) => n.startsWith(PAGES_PREFIX)).map((n) => deps.caches?.delete(n)));
  } catch {
    /* no cache storage, or it failed: a plain reload is still right */
  }
  deps.reload();
}
