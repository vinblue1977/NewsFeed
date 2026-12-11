import type { Feed } from './types';

/** What POST /api/refresh answers: a run was started, the feed is under five minutes old, today's limit is used up, or it failed. */
export type RefreshStatus = 'started' | 'fresh' | 'limit' | 'error';

export const CHECKING = 'Checking for news…';
export const FETCH_FAILED = "Couldn't fetch. Showing the last update.";
export const ALREADY_CURRENT = 'Already up to date';
export const LIMIT_REACHED = 'Fetched enough for today';
export const NOTE_MS = 2500;  // how long the result line stays
export const POLL_MS = 5000;  // how often the feed is checked while the server runs
export const POLL_MAX_MS = 60_000;  // a full run takes about 22 s (27 at most); after this the fetch counts as failed

/** True when `after` is a later stamp than `before` (any stamp is newer than none; stamps that do not parse count as newer if different). */
export function isNewer(after: string, before: string | undefined): boolean {
  if (before === undefined) return true;
  const a = Date.parse(after);
  const b = Date.parse(before);
  return Number.isNaN(a) || Number.isNaN(b) ? after !== before : a > b;
}

/** How many of `items` were not on screen before. */
export function newStoryCount(beforeIds: ReadonlySet<string>, items: readonly { id: string }[]): number {
  return items.reduce((n, item) => n + (beforeIds.has(item.id) ? 0 : 1), 0);
}

const clock = (stamp: string | undefined): string => {
  const d = stamp === undefined ? new Date(NaN) : new Date(stamp);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
};

/** The line once the new feed has arrived. */
export function fetchedMessage(count: number, before: string | undefined): string {
  if (count > 0) return count === 1 ? '1 new story' : `${count} new stories`;
  const at = clock(before);
  return at ? `Nothing new since ${at}` : 'Nothing new';
}

/** The line when the server said not to (or could not) start a run; undefined for "started". */
export function declinedMessage(status: RefreshStatus | undefined): string | undefined {
  if (status === 'fresh') return ALREADY_CURRENT;
  if (status === 'limit') return LIMIT_REACHED;
  if (status === 'started') return undefined;
  return FETCH_FAILED;
}

/**
 * Asks `probe` for the feed every `intervalMs` until its `generated` is newer than `before`, for at most `maxMs`.
 * Resolves with that feed, or undefined on the time limit or when `cancelled()` turns true. A probe that fails (a weak
 * signal) is just asked again.
 */
export async function waitForNewer(
  probe: () => Promise<Feed | undefined>,
  before: string | undefined,
  cancelled: () => boolean = () => false,
  intervalMs = POLL_MS,
  maxMs = POLL_MAX_MS,
): Promise<Feed | undefined> {
  for (let waited = 0; waited < maxMs; waited += intervalMs) {
    await new Promise<void>((resolve) => { setTimeout(resolve, intervalMs); });
    if (cancelled()) return undefined;
    const feed = await probe().catch(() => undefined);
    if (cancelled()) return undefined;
    if (feed && isNewer(feed.generated, before)) return feed;
  }
  return undefined;
}
