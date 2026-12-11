import { parseFeed } from './feed';
import type { Feed } from './types';
import { type Earnings, type Markets, parseEarnings, parseMarkets } from './markets';
import { readAlerts, type PriceAlert } from './alerts';
import { WATCH_KEY } from './settings';
import { type Kernel, parseKernel } from './kernel';
import { type OnThisDay, parseOnThisDay } from './onthisday';
import { parseSchedule, type Schedule } from './schedule';
import { parseScores, type Scores } from './scores';
import type { RefreshStatus } from './fetchflow';
import { parseWeather, type Weather } from './weather';

export const FEED_URL = '/data/feed.json';

export async function loadFeed(signal?: AbortSignal): Promise<Feed> {
  const response = await fetch(FEED_URL, { cache: 'no-cache', signal });
  if (!response.ok) throw new Error(`feed ${response.status}`);
  const feed = parseFeed(await response.json());
  if (!feed) throw new Error('feed is not valid');
  return feed;
}

export const WEATHER_URL = '/data/weather.json';

/** The weather, or undefined for any problem: the strip is optional and must never break the page. */
export async function loadWeather(): Promise<Weather | undefined> {
  try {
    const response = await fetch(WEATHER_URL, { cache: 'no-cache' });
    return response.ok ? parseWeather(await response.json()) : undefined;
  } catch {
    return undefined;
  }
}

export const ONTHISDAY_URL = '/data/onthisday.json';

/** Today's "on this day" fact, or undefined for any problem: the line is optional and must never break the page. */
export async function loadOnThisDay(): Promise<OnThisDay | undefined> {
  try {
    const response = await fetch(ONTHISDAY_URL, { cache: 'no-cache' });
    return response.ok ? parseOnThisDay(await response.json()) : undefined;
  } catch {
    return undefined;
  }
}

export const KERNEL_URL = '/data/kernel.json';

/** The kernel releases, or undefined for any problem: the table is optional and must never break the page. */
export async function loadKernel(): Promise<Kernel | undefined> {
  try {
    const response = await fetch(KERNEL_URL, { cache: 'no-cache' });
    return response.ok ? parseKernel(await response.json()) : undefined;
  } catch {
    return undefined;
  }
}

export const SCORES_URL = '/data/scores.json';

/** The scores, or undefined for any problem: they are optional and must never break the page. */
export async function loadScores(): Promise<Scores | undefined> {
  try {
    const response = await fetch(SCORES_URL, { cache: 'no-cache' });
    return response.ok ? parseScores(await response.json()) : undefined;
  } catch {
    return undefined;
  }
}

export const SCHEDULE_URL = '/data/schedule.json';

/** The NFL schedule, or undefined (no file yet, a stale one, or any problem). */
export async function loadSchedule(now: Date = new Date()): Promise<Schedule | undefined> {
  try {
    const response = await fetch(SCHEDULE_URL, { cache: 'no-cache' });
    return response.ok ? parseSchedule(await response.json(), now) : undefined;
  } catch {
    return undefined;
  }
}

/** The quotes file name: the SHA-256 of the key, as the ingest names it, so the key itself never appears in a URL. */
export async function watchFile(key: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(key));
  return `watch-${[...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('')}`;
}

/** The private watchlist quotes, or undefined (no key, a bad key or any problem). */
export async function loadWatchlist(key: string): Promise<Markets | undefined> {
  if (!WATCH_KEY.test(key)) return undefined;
  try {
    const response = await fetch(`/data/${await watchFile(key)}.json`, { cache: 'no-cache' });
    return response.ok ? parseMarkets(await response.json()) : undefined;
  } catch {
    return undefined;
  }
}

/** The private earnings dates, or undefined (no key, a bad key, no file yet, a stale file or any problem). */
export async function loadEarnings(key: string, now: Date = new Date()): Promise<Earnings | undefined> {
  if (!WATCH_KEY.test(key)) return undefined;
  try {
    const name = (await watchFile(key)).replace(/^watch-/, 'earn-');  // the same hash of the key, under the earnings prefix
    const response = await fetch('/data/' + name + '.json', { cache: 'no-cache' });
    return response.ok ? parseEarnings(await response.json(), now) : undefined;
  } catch {
    return undefined;
  }
}

export const WATCHLIST_API = '/api/watchlist';

/** Read (no `symbols`) or replace the saved watchlist symbols. Resolves to the saved list, or undefined for any problem
 * (a wrong key answers 403). The key goes in the request body, never in a URL. */
export async function watchlistSymbols(key: string, symbols?: string[]): Promise<string[] | undefined> {
  if (!WATCH_KEY.test(key)) return undefined;
  try {
    const response = await fetch(WATCHLIST_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(symbols ? { key, symbols } : { key }),
    });
    if (!response.ok) return undefined;
    const saved = ((await response.json()) as { symbols?: unknown }).symbols;
    return Array.isArray(saved) && saved.every((v) => typeof v === 'string') ? (saved as string[]) : undefined;
  } catch {
    return undefined;
  }
}

/** Read (no `alerts`) or replace the saved price alerts. Resolves to the saved list, or undefined for any problem. */
export async function watchlistAlerts(key: string, alerts?: PriceAlert[]): Promise<PriceAlert[] | undefined> {
  if (!WATCH_KEY.test(key)) return undefined;
  try {
    const response = await fetch(WATCHLIST_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(alerts ? { key, alerts } : { key }),
    });
    return response.ok ? readAlerts(((await response.json()) as { alerts?: unknown }).alerts) : undefined;
  } catch {
    return undefined;
  }
}

export const REFRESH_API = '/api/refresh';

/** Ask the server to run the ingest now. Resolves to its answer, or 'error' for a wrong key, no network or an answer that
 * makes no sense (the page just keeps what it has). The key goes in the body, never in a URL. */
export async function requestRefresh(key: string): Promise<RefreshStatus> {
  if (!WATCH_KEY.test(key)) return 'error';
  try {
    const response = await fetch(REFRESH_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key }),
    });
    if (!response.ok) return 'error';
    const status = ((await response.json()) as { status?: unknown } | null)?.status;
    return status === 'started' || status === 'fresh' || status === 'limit' ? status : 'error';
  } catch {
    return 'error';
  }
}
