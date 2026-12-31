// Browser smoke test: the built app in WebKit at an iPhone size, on invented data (see fixtures.ts).
import { expect, type Locator, type Page, test as base } from '@playwright/test';

import { NOW, serve, WATCH_KEY } from './fixtures';

/** Every test fails on a console error, an uncaught exception or a request the fixtures do not answer. */
const test = base.extend<{ guard: undefined }>({
  guard: [async ({ page, baseURL }, use) => {
    const errors: string[] = [];
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('pageerror', (e) => errors.push(e.message));
    const unexpected = await serve(page, new URL(baseURL ?? '').origin);
    await page.clock.setFixedTime(NOW);
    await page.addInitScript((watchKey) => {
      localStorage.setItem('news.settings', JSON.stringify({ watchKey, myTeams: ['Otters'], following: ['topic:nfl', 'words:lighthouse'], mutedWords: ['zeppelin'] }));
    }, WATCH_KEY);
    await use(undefined);
    expect(errors, 'console errors').toEqual([]);
    expect(unexpected, 'requests without a fixture').toEqual([]);
  }, { auto: true }],
});

const MIN_TAP = 44;
/** The controls whose real hit area is under 44px wide or high. It asks the browser what a finger would hit
 * (elementFromPoint), walking out from the control's centre, so ::after hit areas count and overlapping neighbours do not.
 * A checkbox or field inside a <label> is measured as the whole label, which is what takes the tap. */
function smallTargets(page: Page): Promise<string[]> {
  return page.evaluate((min) => {
    const found: string[] = [];
    for (const el of document.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, summary')) {
      if (!el.checkVisibility({ visibilityProperty: true })) continue;
      const target = el.closest('label') ?? el;
      target.scrollIntoView({ block: 'center', inline: 'center' });
      const box = target.getClientRects()[0];  // the first line of a link that wraps
      if (!box) continue;
      const x = box.left + box.width / 2, y = box.top + box.height / 2;
      const hits = (dx: number, dy: number) => target.contains(document.elementFromPoint(x + dx, y + dy));
      const reach = (dx: number, dy: number) => {
        let d = 0;
        while (d < min && hits(dx * (d + 0.5), dy * (d + 0.5))) d += 0.5;
        return d;
      };
      const width = hits(0, 0) ? reach(-1, 0) + reach(1, 0) : 0;
      const height = hits(0, 0) ? reach(0, -1) + reach(0, 1) : 0;
      if (width < min - 1 || height < min - 1) {  // 1px of slack: hit testing rounds to whole pixels
        const name = el.getAttribute('aria-label') ?? (el.textContent || el.getAttribute('type') || '').trim().slice(0, 40);
        found.push(`${el.tagName.toLowerCase()}.${el.className} "${name}" ${width}x${height}`);
      }
    }
    window.scrollTo(0, 0);
    return found;
  }, MIN_TAP);
}

/** The checks every screen gets: it fits the phone's width and its controls can be tapped. */
async function checkScreen(page: Page, what: string) {
  const { wide, width } = await page.evaluate(() => ({ wide: document.documentElement.scrollWidth, width: window.innerWidth }));
  expect(width, `${what}: the page was zoomed out to fit something`).toBe(page.viewportSize()?.width);
  expect(wide, `${what}: horizontal page scroll`).toBeLessThanOrEqual(width);
  expect.soft(await smallTargets(page), `${what}: tap targets under ${MIN_TAP}px`).toEqual([]);
}

const tab = (page: Page, name: string) => page.getByRole('navigation', { name: 'Sections' }).getByRole('link', { name, exact: true });
const heading = (page: Page, name: string) => page.getByRole('heading', { level: 1, name, exact: true });

// Each screen, with text that shows only once its own data is on screen.
const SCREENS: [string, string, string[]][] = [
  ['For you', '/', ['A sample bridge funding bill moves ahead|Lawmakers debate', 'LOCAL WEATHER', 'Markets ·', 'On this day', 'Following']],
  ['Local', '/#/local', ['Library adds Saturday hours', 'Transit board reviews', 'LOCAL WEATHER']],
  ['Sports', '/#/sports', ['Testville Otters', 'Northland 180/4', 'Sample Open', 'My schedule', 'Otters rally late']],
  ['Showbiz', '/#/films', ['Teaser lands', 'Studio dates']],
  ['Markets', '/#/markets', ['Sample Widgets', 'Upcoming earnings', 'Stocks drift']],
  ['Settings', '/#/settings', ['News sources', 'Source health', 'Notifications']],
  ['Quote', '/#/quote/ZZTA', ['Previous close', 'Next earnings']],
  ['Story', '/#/story/c1', ['Full coverage', 'Related']],
  ['Old article link', '/#/read/us1', ['Open at']],
  ['Sub-topic', '/#/discovery/linux', ['Kernel tinkerers']],
  ['Sports sub-topic', '/#/sports/nfl', ['Otters rally late', 'Testville Otters']],
  ['Showbiz sub-topic', '/#/films/south', ['Teaser lands']],
];

for (const [name, path, texts] of SCREENS) {
  test(`${name} renders, fits and can be tapped`, async ({ page }) => {
    await page.goto(path);
    for (const text of texts) await expect(page.getByText(new RegExp(text, 'i')).first()).toBeVisible();
    if (name === 'Settings') {
      await page.evaluate(() => { for (const d of document.querySelectorAll('details')) d.open = true; });
      await expect(page.getByText('alerts loaded')).toBeVisible();
    }
    await checkScreen(page, name);
  });
}

test('the tab bar reaches every tab', async ({ page }) => {
  await page.goto('/');
  for (const name of ['Local', 'Sports', 'Showbiz', 'Markets', 'For you']) {
    await tab(page, name).click();
    await expect(heading(page, name)).toBeVisible();
    await expect(tab(page, name)).toHaveAttribute('aria-current', 'page');
  }
});

test('each For you chip renders', async ({ page }) => {
  await page.goto('/');
  const chips = page.getByRole('navigation', { name: 'Topics' });
  for (const [chip, sub, text] of [
    ['US', 'General', 'invented lighthouse'], ['US', 'Politics', 'mock forum'], ['World', '', 'ferry service'], ['India', '', 'monsoon museum'],
    ['Tech', 'All', 'pocket gadget'], ['Tech', 'AI', 'imaginary postcards'], ['Tech', 'Linux', 'Kernel tinkerers'], ['Business', '', 'sample retailer'],
  ] as const) {
    await chips.getByRole('button', { name: chip, exact: true }).click();
    if (sub) await page.getByRole('group').getByRole('button', { name: sub, exact: true }).click();
    await expect(page.getByText(text).first()).toBeVisible();
    if (sub === 'Linux') await expect(page.getByRole('table', { name: 'Linux kernel releases' })).toBeVisible();
    await checkScreen(page, `${chip} ${sub}`);
  }
});

test('the catch-up card renders, can be tapped and can be dismissed', async ({ page }) => {
  await page.addInitScript((at) => localStorage.setItem('news.lastVisit', String(at)), NOW.getTime() - 48 * 3600_000);  // before every fixture story
  await page.goto('/');
  const card = page.getByRole('region', { name: 'Catch me up' });
  await expect(card.getByRole('link').first()).toBeVisible();
  await checkScreen(page, 'For you with the catch-up card');  // probes the dismiss button with the rest
  await card.getByRole('button', { name: 'Dismiss catch me up' }).click();
  await expect(card).toBeHidden();
});

/** The chip is fully inside its row, not just somewhere in the DOM. */
async function expectInRow(row: Locator, chip: Locator) {
  await expect(chip).toHaveAttribute('aria-pressed', 'true');
  const [outer, inner] = [await row.boundingBox(), await chip.boundingBox()];
  if (!outer || !inner) throw new Error('chip row not on screen');
  expect(inner.x, 'chip cut off on the left').toBeGreaterThanOrEqual(outer.x - 0.5);
  expect(inner.x + inner.width, 'chip cut off on the right').toBeLessThanOrEqual(outer.x + outer.width + 0.5);
}

// The last chip of each row starts off screen, so these fail if the row is not scrolled to it again. Showbiz's chips all fit an
// iPhone 14, so it runs at the narrowest iPhone width. Sports has no case: its three sports fit even there.
for (const [from, chipName, path, rowName, width] of [
  ['For you', 'Business', '/', 'Topics', 390],
  ['Showbiz', 'Hollywood', '/#/films', 'Showbiz', 320],
] as const) {
  test(`the ${chipName} chip is still in view after leaving ${from} and returning`, async ({ page }) => {
    await page.setViewportSize({ width, height: 664 });
    await page.goto(path);
    const row = page.getByRole('navigation', { name: rowName });
    const chip = row.getByRole('button', { name: chipName, exact: true });
    expect(await row.evaluate((r) => r.scrollWidth > r.clientWidth), 'the row should overflow').toBe(true);
    await chip.click();
    await expectInRow(row, chip);
    await tab(page, 'Local').click();
    await expect(heading(page, 'Local')).toBeVisible();
    await page.goBack();
    await expectInRow(row, chip);
  });
}

for (const width of [390, 320]) {
  test(`set scores stay on one line beside a long name at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 664 });
    await page.goto('/#/sports');
    const scores = page.locator('.g .teams b', { hasText: '7 6 7 6 7' });
    await expect(scores).toBeVisible();
    expect((await scores.boundingBox())?.height, 'the set scores wrapped').toBeLessThan(30);  // one 15px line
  });
}
