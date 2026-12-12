import { describe, expect, it, vi } from 'vitest';

import { bundleIn, CHECK_GAP_MS, dueForCheck, fetchLatest, reloadFresh, runningBundle, showPrompt, updateAvailable } from './version';

const BUILT = `<!doctype html><html><head>
  <script type="module" crossorigin src="/assets/index-AbC123_x.js"></script>
  <link rel="modulepreload" crossorigin href="/assets/index-OtherChunk.js">
  <link rel="stylesheet" crossorigin href="/assets/index-Zz9.css">
</head><body><div id="app"></div></body></html>`;

describe('bundleIn', () => {
  it('finds the entry script, not a preload link or the stylesheet', () => {
    expect(bundleIn(BUILT)).toBe('/assets/index-AbC123_x.js');
  });
  it('takes the attributes in any order and either quote', () => {
    expect(bundleIn(`<script src='/assets/index-1.js' type='module'></script>`)).toBe('/assets/index-1.js');
    expect(bundleIn(`<script crossorigin type=module src=/assets/index-2.js></script>`)).toBe('/assets/index-2.js');
  });
  it('does not mistake data-src for src', () => {
    expect(bundleIn(`<script type="module" data-src="/x.js" src="/assets/index-3.js"></script>`)).toBe('/assets/index-3.js');
  });
  it('ignores classic scripts and pages without one', () => {
    expect(bundleIn(`<script src="/assets/analytics.js"></script>`)).toBeUndefined();
    expect(bundleIn('<html>Service unavailable</html>')).toBeUndefined();
    expect(bundleIn('')).toBeUndefined();
  });
});

describe('runningBundle', () => {
  const doc = (src: string | null) => ({ querySelector: () => (src === null ? null : { getAttribute: () => src }) }) as unknown as Document;
  it('reads the module script of the page', () => {
    expect(runningBundle(doc('/assets/index-AbC123_x.js'))).toBe('/assets/index-AbC123_x.js');
  });
  it('is undefined when there is none, or when it is not a built file (development)', () => {
    expect(runningBundle(doc(null))).toBeUndefined();
    expect(runningBundle(doc('/src/main.tsx'))).toBeUndefined();
  });
});

describe('updateAvailable and showPrompt', () => {
  it('needs two known, different bundles', () => {
    expect(updateAvailable('/assets/a.js', '/assets/b.js')).toBe(true);
    expect(updateAvailable('/assets/a.js', '/assets/a.js')).toBe(false);
    expect(updateAvailable(undefined, '/assets/b.js')).toBe(false);
    expect(updateAvailable('/assets/a.js', undefined)).toBe(false);
  });
  it('stays quiet for a dismissed version and asks again for a newer one', () => {
    expect(showPrompt('/assets/a.js', '/assets/b.js', undefined)).toBe(true);
    expect(showPrompt('/assets/a.js', '/assets/b.js', '/assets/b.js')).toBe(false);
    expect(showPrompt('/assets/a.js', '/assets/c.js', '/assets/b.js')).toBe(true);
    expect(showPrompt('/assets/a.js', '/assets/a.js', undefined)).toBe(false);
  });
});

describe('dueForCheck', () => {
  it('allows the first check, then one per gap', () => {
    expect(dueForCheck(1_000, undefined)).toBe(true);
    expect(dueForCheck(1_000 + CHECK_GAP_MS - 1, 1_000)).toBe(false);
    expect(dueForCheck(1_000 + CHECK_GAP_MS, 1_000)).toBe(true);
    expect(dueForCheck(5_000, 1_000, 10_000)).toBe(false);
  });
  it('allows a check when the clock went backwards', () => {
    expect(dueForCheck(500, 1_000)).toBe(true);
  });
});

describe('fetchLatest', () => {
  const answer = (ok: boolean, body = '') => vi.fn(() => Promise.resolve({ ok, text: () => Promise.resolve(body) } as Response));
  it('reads the deployed bundle and never from the browser copy', async () => {
    const fetchFn = answer(true, BUILT);
    expect(await fetchLatest(fetchFn)).toBe('/assets/index-AbC123_x.js');
    expect(fetchFn).toHaveBeenCalledWith('/index.html', { cache: 'no-store' });
  });
  it('is undefined for a server error, a page without a bundle, and no connection', async () => {
    expect(await fetchLatest(answer(false, BUILT))).toBeUndefined();
    expect(await fetchLatest(answer(true, '<html>maintenance</html>'))).toBeUndefined();
    expect(await fetchLatest(vi.fn(() => Promise.reject(new Error('offline'))))).toBeUndefined();
  });
});

describe('reloadFresh', () => {
  it('drops only the kept pages, then reloads', async () => {
    const deleted: string[] = [];
    const reload = vi.fn();
    const caches = { keys: () => Promise.resolve(['news-pages-v1', 'news-assets-v1', 'news-data-v1']), delete: (n: string) => { deleted.push(n); return Promise.resolve(true); } };
    await reloadFresh({ caches, reload });
    expect(deleted).toEqual(['news-pages-v1']);
    expect(reload).toHaveBeenCalledOnce();
  });
  it('still reloads with no cache storage or when it fails', async () => {
    const reload = vi.fn();
    await reloadFresh({ reload });
    await reloadFresh({ caches: { keys: () => Promise.reject(new Error('denied')), delete: () => Promise.resolve(true) }, reload });
    expect(reload).toHaveBeenCalledTimes(2);
  });
});
