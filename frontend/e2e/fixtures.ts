// Invented data for the browser smoke test: no real people, teams, publishers or places. Every date hangs off NOW, which the
// test also gives the browser's clock, so nothing ever goes stale.
import type { Page } from '@playwright/test';

export const NOW = new Date('2031-03-12T18:00:00Z');  // a Wednesday
export const WATCH_KEY = 'smoketestsmoketest';

const ago = (hours: number) => new Date(NOW.getTime() - hours * 3600_000).toISOString();
const ahead = (days: number) => new Date(NOW.getTime() + days * 86400_000).toISOString();

const SOURCES = ['Example Wire', 'Sample Gazette', 'The Placeholder Daily Chronicle and Evening Advertiser'];
let count = 0;
function item(id: string, topic: string, title: string, more: Record<string, unknown> = {}) {
  count += 1;
  return {
    id, topic, title, url: `https://news.example.com/${id}`, summary: 'An invented summary.', published: ago(count / 2),
    source: SOURCES[count % SOURCES.length], ...(count % 2 ? { img: `${'a'.repeat(15)}${count % 10}.png` } : {}), ...more,
  };
}

const items = [
  item('c1a', 'us', 'Lawmakers debate a sample bridge funding bill', { cluster: 'c1' }),
  item('c1b', 'us', 'Sample bridge funding bill clears a committee', { cluster: 'c1', source: SOURCES[0] }),
  item('c1c', 'us', 'What the sample bridge bill would pay for', { cluster: 'c1', source: SOURCES[2] }),
  item('us1', 'us', 'Volunteers restore an invented lighthouse'),
  item('us2', 'us', 'Unbroken: Supercalifragilisticexpialidocioussupercalifragilisticexpialidocious'),
  item('pol1', 'us', 'Candidates trade jabs at a mock forum', { subtopic: 'politics' }),
  item('wor1', 'world', 'Fictional ferry service returns after repairs'),
  item('ind1', 'india', 'Invented monsoon museum opens its doors'),
  item('tec1', 'tech', 'A pocket gadget that folds three ways'),
  item('ai1', 'tech', 'New AI model sorts imaginary postcards'),
  item('lin1', 'tech', 'Kernel tinkerers polish a sample scheduler', { subtopic: 'linux' }),
  item('biz1', 'business', 'Stocks drift while a sample retailer reports earnings', { subtopic: 'markets' }),
  item('nfl1', 'sports', 'Otters rally late in a practice thriller', { subtopic: 'nfl' }),
  item('cri1', 'sports', 'Openers steady the chase in a pretend final', { subtopic: 'cricket' }),
  item('ten1', 'sports', 'Qualifier stuns the top seed in three sets', { subtopic: 'tennis' }),
  item('sou1', 'entertainment', 'Teaser lands for a made-up southern epic', { subtopic: 'south' }),
  item('bol1', 'entertainment', 'Composer finishes the score for a mock musical', { subtopic: 'bollywood' }),
  item('hol1', 'entertainment', 'Studio dates its imaginary space sequel', { subtopic: 'hollywood' }),
  item('loc1', 'local', 'Library adds Saturday hours in Testville'),
  item('chi1', 'chicago', 'Transit board reviews a sample timetable'),
  item('sci1', 'science', 'Telescope club spots a pretend comet', { subtopic: 'science' }),
];

// More stories two outlets cover: "Catch me up" shows nothing with fewer than three besides the top story.
const PAIRS = [
  ['c2', 'world', 'Harbor cranes resume work at a fictional port', 'Fictional port unions accept the crane schedule'],
  ['c3', 'business', 'Imaginary bakery chain plans new ovens', 'Ovens order lifts the imaginary bakery chain'],
  ['c4', 'india', 'Invented rail line tests quieter coaches', 'Quieter coaches roll along the invented rail line'],
] as const;
for (const [id, topic, first, second] of PAIRS) {
  items.push(item(`${id}a`, topic, first, { cluster: id, source: SOURCES[0] }), item(`${id}b`, topic, second, { cluster: id, source: SOURCES[1] }));
}

const feed = {
  generated: ago(0.1), items,
  clusters: [{ id: 'c1', title: 'A sample bridge funding bill moves ahead', topic: 'us', lead: 'c1a', published: ago(0.5), sources: 3, items: ['c1a', 'c1b', 'c1c'] },
    ...PAIRS.map(([id, topic, title]) => ({ id, title, topic, lead: `${id}a`, published: ago(2), sources: 2, items: [`${id}a`, `${id}b`] }))],
  sources: { wire: { name: 'Example Wire', ok: true, items: 9 }, gazette: { name: 'Sample Gazette', ok: false, items: 0, error: 'timeout' } },
};

const quote = (symbol: string, name: string, changePct: number) => ({
  ok: true, symbol, name, price: 123.45, prev_close: 122, day_open: 122.5, day_high: 124, day_low: 121, change: changePct * 1.22,
  change_pct: changePct, currency: 'USD', open: true, last_trade: ago(0.1), history: [110, 115, 112, 120], series: [122, 123, 121, 124],
});

const game = (id: string, state: string, start: string) => ({
  id, state, start, detail: state === 'pre' ? 'Sunday' : 'Q3 4:12', url: 'https://scores.example.com/game',
  away: { name: 'Testville Otters', score: state === 'pre' ? null : 14 }, home: { name: 'Sampleton Herons', score: state === 'pre' ? null : 10 },
});

const data: Record<string, unknown> = {
  'feed.json': feed,
  'weather.json': {
    generated: ago(0.1), current: { temp: 51, code: 2, is_day: true }, daily: [{ high: 58, low: 40 }], alerts_ok: true, alerts: [],
    hourly: Array.from({ length: 12 }, (_, h) => ({ time: ago(-h).slice(0, 16), temp: 50 + h, pop: h * 8, code: 2 })),
  },
  'onthisday.json': { days: { [NOW.toISOString().slice(0, 10)]: { year: 1900, text: 'An invented society held its first meeting.' } } },
  'kernel.json': { generated: ago(1), rows: ['Mainline', 'Stable', 'Longterm'].map((branch) => ({ branch, version: '9.9.9', released: '2031-03-01' })) },
  'scores.json': {
    generated: ago(0.05),
    nfl: { ok: true, entries: [game('g1', 'live', ago(1)), game('g2', 'pre', ahead(4))] },
    cricket: { ok: true, entries: [{ id: 'm1', line: 'Northland 180/4 v Southland 120/2', live: true, url: 'https://scores.example.com/match' }] },
    tennis: { ok: true, entries: [{ id: 't1', state: 'final', detail: 'Final', start: ago(3), tournament: 'Sample Open', players: [{ name: 'Alexander Sampleton Examplehurst', sets: [7, 6, 7, 6, 7], winner: true }, { name: 'B. Example', sets: [6, 7, 6, 7, 5] }] }] },
  },
  'schedule.json': {
    generated: ago(1), partial_weeks: [],
    games: [1, 2, 3, 4, 5, 6].map((week) => ({ id: `s${week}`, week, start: ahead(week * 7), home: { name: 'Testville Otters', abbr: 'TVO' }, away: { name: 'Sampleton Herons', abbr: 'SMH' } })),
  },
};

const watch = { generated: ago(0.05), indexes: [], tickers: [quote('ZZTA', 'Sample Widgets', 1.2), quote('ZZTB', 'Example Holdings', -0.8)] };
const earnings = { generated: ago(1), items: [{ symbol: 'ZZTA', date: ahead(1).slice(0, 10), time: 'post', eps: 1.5 }] };

const PIXEL = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';

/** Serves /data and /api from the above. Returns the requests that had no answer here (another origin, or an unknown file);
 * they are cut off, so the test never reaches the network. */
export async function serve(page: Page, origin: string): Promise<string[]> {
  const unexpected: string[] = [];
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const name = url.pathname.replace(/^\/data\//, '');
    if (url.origin !== origin) {
      unexpected.push(url.href);
      return route.abort();
    }
    if (url.pathname === '/api/watchlist') return route.fulfill({ json: { symbols: ['ZZTA', 'ZZTB'], alerts: [] } });
    if (!url.pathname.startsWith('/data/') && !url.pathname.startsWith('/api/')) return route.continue();
    if (name.startsWith('img/')) return route.fulfill({ contentType: 'image/png', body: Buffer.from(PIXEL, 'base64') });
    if (/^watch-[0-9a-f]{64}\.json$/.test(name)) return route.fulfill({ json: watch });
    if (/^earn-[0-9a-f]{64}\.json$/.test(name)) return route.fulfill({ json: earnings });
    const body = data[name];
    if (body) return route.fulfill({ json: body });
    unexpected.push(url.href);
    return route.abort();
  });
  return unexpected;
}
