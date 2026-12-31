import type { Cluster, Feed, Item, SourceStatus, Topic } from './types';
import type { CatchCard } from './visit';

/** What the home chips filter by: a topic, everything (`all`), or one of the narrower views in a chip's second row: Politics (the US stories tagged politics), AI and Linux (parts of the Technology topic). `us` as a view is General: the US stories not tagged politics. */
export type HomeView = Topic | 'all' | 'ai' | 'politics' | 'linux';

export const TOPICS: { id: HomeView; label: string }[] = [
  { id: 'all', label: 'For you' },
  { id: 'us', label: 'US' },
  { id: 'world', label: 'World' },
  { id: 'india', label: 'India' },
  { id: 'tech', label: 'Tech' },
  { id: 'business', label: 'Business' },
  { id: 'science', label: 'Science' },
];

/** The second row under a chip: `All` (the chip itself) and its narrower views. */
export const SUB_CHIPS: Partial<Record<HomeView, { id: HomeView; label: string }[]>> = {
  us: [{ id: 'us', label: 'General' }, { id: 'politics', label: 'Politics' }],
  tech: [{ id: 'tech', label: 'All' }, { id: 'ai', label: 'AI' }, { id: 'linux', label: 'Linux' }],
};

/** The top-row chip a view belongs to (Politics is under US; AI and Linux are under Tech). */
export function chipFor(view: HomeView): HomeView {
  return TOPICS.find((t) => SUB_CHIPS[t.id]?.some((s) => s.id === view))?.id ?? view;
}

/** Topics with a tab of their own (Local, Sports, Entertainment) or a chip of their own only (Science): `stories(feed, 'all')` (For You) leaves them out. */
const TAB_ONLY_TOPICS: ReadonlySet<string> = new Set(['local', 'sports', 'entertainment', 'science']);
const LABELS = new Map<string, string>([...TOPICS.map((t) => [t.id, t.label] as const), ['tech', 'Technology'], ['politics', 'Politics'], ['ai', 'AI'], ['linux', 'Linux'], ['local', 'Local'], ['sports', 'Sports'], ['entertainment', 'Entertainment'], ['science', 'Science'], ['chicago', 'Chicago']]);
const STALE_AFTER_MS = 3 * 60 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;

/** The outlets header: at most two names, then "+N" for every other outlet in the story (total can exceed the names we hold). */
export function outletsLine(outlets: string[], total: number): { names: string[]; more: number } {
  const names = outlets.slice(0, 2);
  return { names, more: Math.max(0, total - names.length) };
}

export function topicLabel(topic: string): string {
  return LABELS.get(topic) ?? topic;
}

/** Only web links are ever rendered as links; anything else in the feed is dropped to '#'. */
export function safeUrl(url: string): string {
  try {
    const u = new URL(url);
    return u.protocol === 'https:' || u.protocol === 'http:' ? u.href : '#';
  } catch {
    return '#';
  }
}

export function timeAgo(iso: string, now: Date): string {
  const minutes = Math.max(0, Math.floor((now.getTime() - new Date(iso).getTime()) / 60000));
  if (Number.isNaN(minutes)) return '';
  if (minutes < 60) return `${Math.max(1, minutes)} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} d ago`;
}

export function isStale(generated: string, now: Date): boolean {
  return now.getTime() - new Date(generated).getTime() > STALE_AFTER_MS;
}

/** Ask for the feed again: nothing on screen or a stale feed, and the budget of retries is not spent. */
export function shouldRetryStale(generated: string | undefined, now: Date, tries: number, max: number): boolean {
  return tries < max && (generated === undefined || isStale(generated, now));
}

/** A stable colour for a source's round badge, so the same source always looks the same. */
export function badgeColor(source: string): string {
  let h = 0;
  for (const ch of source) h = (h * 31 + (ch.codePointAt(0) ?? 0)) % 360;
  return `hsl(${h} 38% 42%)`;
}

export function initial(source: string): string {
  return (source.trim()[0] ?? '?').toUpperCase();
}

const isText = (v: unknown): v is string => typeof v === 'string' && v !== '';

function validItem(v: unknown): v is Item {
  const i = v as Partial<Item> | null;
  return !!i && isText(i.id) && isText(i.title) && isText(i.url) && isText(i.published) && isText(i.source) && isText(i.topic);
}

const IMAGE_NAME = /^[0-9a-f]{16}\.(jpg|png|webp)$/;

/** Where a story's picture is served from (our own site), or undefined. Only names of the exact shape the ingest writes are used. */
export function imageSrc(item: Item): string | undefined {
  return typeof item.img === 'string' && IMAGE_NAME.test(item.img) ? `/data/img/${item.img}` : undefined;
}

function validCluster(v: unknown): v is Cluster {
  const c = v as Partial<Cluster> | null;
  return !!c && isText(c.id) && isText(c.lead) && Array.isArray(c.items) && typeof c.sources === 'number';
}

/** Whether the item's picture may open a big card: it has one, and ingest did not mark it flat (a logo or screenshot on white,
 * which on the dark app reads as an empty white box). Anything but a real `true` counts as not flat, so an old feed still works. */
export function leadPicture(item: Item): boolean {
  return imageSrc(item) !== undefined && item.imgFlat !== true;
}

/** The feed if it has the right shape; entries that are malformed are dropped, so one bad item cannot blank the page. */
export function parseFeed(value: unknown): Feed | undefined {
  const v = value as Partial<Feed> | null;
  if (!v || typeof v.generated !== 'string' || !Array.isArray(v.items) || !Array.isArray(v.clusters)) return undefined;
  return { generated: v.generated, items: v.items.filter(validItem), clusters: v.clusters.filter(validCluster), sources: parseSources(v.sources) };
}

/** The per-feed status map, keeping only well-formed entries; missing or malformed data is just no health list. */
function parseSources(value: unknown): Record<string, SourceStatus> | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const num = (n: unknown) => (typeof n === 'number' && n > 0 ? n : undefined);
  const entries: [string, SourceStatus][] = [];
  for (const [id, raw] of Object.entries(value)) {
    const s = raw as Partial<SourceStatus> | null;
    if (!s || typeof s !== 'object' || typeof s.ok !== 'boolean' || typeof s.items !== 'number') continue;
    entries.push([id.slice(0, 60), {
      ok: s.ok, items: s.items,
      ...(typeof s.name === 'string' ? { name: s.name.slice(0, 60) } : {}),
      ...(num(s.filtered) ? { filtered: s.filtered as number } : {}),
      ...(num(s.blocked) ? { blocked: s.blocked as number } : {}),
      ...(num(s.duplicates) ? { duplicates: s.duplicates as number } : {}),
      ...(typeof s.error === 'string' ? { error: s.error.slice(0, 200) } : {}),
    }]);
  }
  return Object.fromEntries(entries);  // fromEntries makes own properties, so an id like "__proto__" cannot change the prototype
}

export interface Story {
  item: Item;
  cluster: Cluster | undefined;
  sources: number;
  outlets?: string[];  // the distinct sources present for a clustered story, the lead's first
  ai?: true;  // a Technology story about AI: its lead headline, or any headline in its cluster, is (set by `stories`; the AI chip lists these)
}

/** The topic a story is labelled with: its cluster's (what most of the articles are filed under), not the lead article's, which
 * can be the odd one out (a CNBC article leading a US story). */
export function storyTopic(s: Story): Topic {
  return s.cluster?.topic ?? s.item.topic;
}

/** The distinct sources among a cluster's members, the lead item's source first. */
function outletsOf(lead: Item, members: Item[]): string[] {
  return [...new Set([lead.source, ...members.map((m) => m.source)])];
}

const AI_CASED = /\b(?:AI|A\.I\.|LLMs?|GPT-?\d[\w.]*|xAI|AGI|Claude|Gemini|Grok|Copilot|Perplexity)\b/;  // case matters: "AI" and "Claude" are names, "ai" and "llama" are not
const AI_WORDS = /\b(?:artificial intelligence|machine learning|deep learning|neural net(?:work)?s?|generative|agentic|chatbots?|chatgpt|openai|anthropic|deepmind|nano banana|hugging ?face)\b/i;

/** Whether a headline is about AI: it names AI or a well-known model, lab or product. A headline test only, so a summary that
 * mentions "model" in passing does not count. */
export function isAi(item: Item): boolean {
  return AI_CASED.test(item.title) || AI_WORDS.test(item.title);
}

/** One story per cluster, newest first. The cluster's lead item stands for it; if the lead is missing, the newest member in
 * this topic does. A news tab (not `all`, not local or sports) lists only the clusters that belong to its topic, so a story is
 * in one tab only. Unclustered items stand alone. `tech` is its whole topic, with `ai` and `linux` (the second row) parts of it,
 * and a Linux AI story is in both. The US topic is split in two, `us` (General) and `politics`, so no story is in both.
 * `all` is every topic except the tab-only ones (local, sports, entertainment, science), which only their own topic returns. */
export function stories(feed: Feed, topic: HomeView): Story[] {
  if (topic === 'politics') return collect(feed, 'us').filter((s) => s.item.subtopic === 'politics');
  if (topic === 'ai') return collect(feed, 'tech').filter((s) => s.ai);  // every AI story, Linux ones too
  if (topic === 'linux') return collect(feed, 'tech').filter((s) => s.item.subtopic === 'linux');
  if (topic === 'us') return collect(feed, 'us').filter((s) => s.item.subtopic !== 'politics');
  return collect(feed, topic);
}

/** What a chip's list shows, newest first. As `stories`, except Science: every story tagged science, including the few from US or
 * World feeds (those stay in their own chip too). */
export function viewStories(feed: Feed, view: HomeView): Story[] {
  if (view !== 'science') return stories(feed, view);
  return uniqueStories([...stories(feed, 'science'), ...stories(feed, 'all')].filter((s) => subtopicOf(s.item) === 'science'))
    .sort((a, b) => b.item.published.localeCompare(a.item.published));
}

/** `list` without a second row for a cluster (or item) already in it: lists joined from two topics can hold both. */
export function uniqueStories(list: Story[]): Story[] {
  const seen = new Set<string>();
  return list.filter((s) => {
    const key = s.cluster?.id ?? s.item.id;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function collect(feed: Feed, topic: HomeView): Story[] {
  const out = collectStories(feed, topic);
  if (topic === 'tech' || topic === 'all') {  // a story counts as AI when any of its headlines is, not only the lead's, which changes as sources rotate
    const aiClusters = new Set(feed.items.filter((i) => i.topic === 'tech' && i.cluster && isAi(i)).map((i) => i.cluster));
    for (const s of out) if (s.item.topic === 'tech' && (isAi(s.item) || (s.cluster !== undefined && aiClusters.has(s.cluster.id)))) s.ai = true;
  }
  return out;
}

function collectStories(feed: Feed, topic: HomeView): Story[] {
  const wanted = (i: Item) => (topic === 'all' ? !TAB_ONLY_TOPICS.has(i.topic) : i.topic === topic);
  const members = new Map<string, Item[]>();
  const loose: Item[] = [];
  for (const item of feed.items) {
    if (!wanted(item)) continue;
    if (item.cluster) members.set(item.cluster, [...(members.get(item.cluster) ?? []), item]);
    else loose.push(item);
  }
  const out: Story[] = loose.map((item) => ({ item, cluster: undefined, sources: 1 }));
  const known = new Set<string>();
  for (const c of feed.clusters) {
    known.add(c.id);
    if (topic === 'all' && TAB_ONLY_TOPICS.has(c.topic)) continue;  // a local cluster stays in the Local tab, whatever else joined it
    if (topic !== 'all' && !TAB_ONLY_TOPICS.has(topic) && c.topic !== topic) continue;  // a news tab shows only the stories that belong to it: one story, one tab
    const here = members.get(c.id) ?? [];
    const item = here.find((i) => i.id === c.lead) ?? [...here].sort((a, b) => b.published.localeCompare(a.published))[0];
    if (item) out.push({ item, cluster: c, sources: c.sources, outlets: outletsOf(item, here) });
  }
  for (const [id, here] of members) {  // a cluster id the feed does not describe: still show the story
    const item = [...here].sort((a, b) => b.published.localeCompare(a.published))[0];
    if (!known.has(id) && item) out.push({ item, cluster: undefined, sources: 1 });
  }
  return out.sort((a, b) => b.item.published.localeCompare(a.item.published));
}

const HOUR_MS = 3600_000;
const BREAKING_HOURS_PER_SOURCE = 2;  // each extra source covering a story makes it rank as this much newer...
const BREAKING_MAX_EXTRA_SOURCES = 3;  // ...up to this many extra sources
const BREAKING_FADE_MS = DAY_MS;  // ...and the lift fades away smoothly over a day, so an old story cannot climb or drop suddenly
export const BREAKING_STEP_MS = 15 * 60_000;  // the screen re-ranks on this clock, not every minute, so the list does not shuffle while read

/** `list` ordered for a sports reader: newest first, except that a story many sources are covering ranks as if it were newer,
 * by two hours for each extra source (at most three, so at most six hours), fading to nothing as the story reaches a day old.
 * The sort is stable (ties keep the input order) and an unreadable date sorts last. */
export function byBreaking(list: Story[], now: Date): Story[] {
  const score = (s: Story): number => {
    const at = Date.parse(s.item.published);
    if (Number.isNaN(at)) return -Infinity;
    const sources = Number.isFinite(s.sources) ? s.sources : 1;
    const extra = Math.min(Math.max(sources - 1, 0), BREAKING_MAX_EXTRA_SOURCES);
    const fade = Math.max(0, 1 - Math.max(0, now.getTime() - at) / BREAKING_FADE_MS);  // a future date counts as just now
    return at + extra * BREAKING_HOURS_PER_SOURCE * HOUR_MS * fade;
  };
  return list
    .map((s) => ({ s, k: score(s) }))
    .sort((a, b) => (a.k === b.k ? 0 : b.k - a.k))
    .map((x) => x.s);
}

const MIX_MAX_RUN = 2;  // at most this many stories in a row from one source...
const MIX_LOOKAHEAD = 8;  // ...when another source has a story within this many places

/** The story that opens a sub-topic list as a big card: among the newest few with a picture, the one the most outlets cover
 * (the newest of equals). None when no recent story has a picture. */
const LEAD_POOL = 10;
export function leadOf(list: Story[]): Story | undefined {
  let best: Story | undefined;
  for (const s of list.slice(0, LEAD_POOL)) if (leadPicture(s.item) && (!best || s.sources > best.sources)) best = s;
  return best;
}

/** `list` (newest first) cut into runs by age: under an hour, under a day, older. Empty buckets are left out and each keeps the
 * list's order. A story dated in the future counts as the last hour. */
export function timeBuckets(list: Story[], now: Date): { label: string; items: Story[] }[] {
  const buckets = [{ label: 'Last hour', items: [] as Story[] }, { label: 'Past day', items: [] as Story[] }, { label: 'Earlier', items: [] as Story[] }];
  for (const s of list) {
    const age = now.getTime() - new Date(s.item.published).getTime();
    const at = age < 3_600_000 ? 0 : age < 86_400_000 ? 1 : 2;
    buckets[at]?.items.push(s);
  }
  return buckets.filter((b) => b.items.length > 0);
}

/** `list` with long runs from one source broken up: after MIX_MAX_RUN single-source stories in a row from the same source, the
 * next story from a different source (looking at most MIX_LOOKAHEAD places ahead) comes next. A story that several sources cover
 * is never moved and never counts towards a run, so the breaking-news order holds. Nothing is dropped, each source keeps its
 * own order, and when no other source is nearby the order is unchanged. */
export function mixSources(list: Story[]): Story[] {
  const rest = [...list];
  const out: Story[] = [];
  let runSource: string | undefined;  // the source of the latest run of single-source stories...
  let runLength = 0;  // ...and how long it is
  while (rest.length > 0) {
    const first = rest[0];
    let at = 0;
    if (first && first.sources <= 1 && runLength >= MIX_MAX_RUN && first.item.source === runSource) {
      const other = rest.slice(0, MIX_LOOKAHEAD).findIndex((s) => s.sources <= 1 && s.item.source !== runSource);
      at = Math.max(other, 0);
    }
    const [next] = rest.splice(at, 1);
    if (!next) break;
    out.push(next);
    if (next.sources > 1) {  // a widely covered story ends the run
      runSource = undefined;
      runLength = 0;
    } else if (next.item.source === runSource) {
      runLength += 1;
    } else {
      runSource = next.item.source;
      runLength = 1;
    }
  }
  return out;
}

/** How old a story is. Unparseable dates give NaN (never "recent"); a date in the future counts as just now. */
function ageMs(iso: string, now: Date): number {
  return Math.max(0, now.getTime() - new Date(iso).getTime());
}

/** Stories from the last day (an unparseable date is not recent). */
function recentOnly(list: Story[], now: Date): Story[] {
  return list.filter((s) => ageMs(s.item.published, now) < DAY_MS);
}

/** `list` (newest first) split into the last 24 hours and everything older; stories with an unparseable date come last. */
export function splitRecent(list: Story[], now: Date): { recent: Story[]; earlier: Story[] } {
  const recent: Story[] = [];
  const earlier: Story[] = [];
  const undated: Story[] = [];
  for (const s of list) {
    const age = ageMs(s.item.published, now);
    (Number.isNaN(age) ? undated : age < DAY_MS ? recent : earlier).push(s);
  }
  return { recent, earlier: [...earlier, ...undated] };
}

const HEAT_HALF_LIFE_H = 6;  // a story's coverage counts half as much every six hours...
const HEAT_MAX_SOURCES = 6;  // ...and counts at most this many sources, so one huge story cannot hold the top all day

/** How much a story should lead right now: its sources (at most HEAT_MAX_SOURCES), halving every HEAT_HALF_LIFE_H hours of age.
 * A future date counts as just now; an unreadable one scores lowest. */
export function heat(s: Story, now: Date): number {
  const age = ageMs(s.item.published, now);
  if (Number.isNaN(age)) return -Infinity;
  const sources = Number.isFinite(s.sources) ? Math.min(Math.max(s.sources, 1), HEAT_MAX_SOURCES) : 1;
  return sources * 0.5 ** (age / HOUR_MS / HEAT_HALF_LIFE_H);
}

/** Hottest first (ties: newest). */
const byHeat = (now: Date) => (a: Story, b: Story) => heat(b, now) - heat(a, now) || b.item.published.localeCompare(a.item.published);

/** The lead story: the hottest story from the last day that more than one source covers (none: the hottest of all), so a big
 * story leads while it is fresh and gives way to newer ones through the day. */
export function topStory(list: Story[], now: Date): Story | undefined {
  const recent = [...recentOnly(list, now)].sort(byHeat(now));
  return recent.find((s) => s.sources > 1) ?? recent[0];
}

const SAME_SHARED = 3;  // headlines about one thing share this many distinctive words...
const SAME_CONTAINED = 0.33;  // ...making up at least this share of the shorter one
const STOPWORDS = new Set(('a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its '
  + 'may more new not of on one or our out over says say said she so than that the their them then there these they this '
  + 'to up us was we were what when where which who why will with would you your after about amid just now also latest '
  + 'live update updates watch video photos report reports').split(' '));

const SAME_OWN = 2;  // ...at least this many of them not stock news words, so "Supreme Court rules" alone is no match
const STOCK = new Set('supreme court rule judge president donald trump biden white house senate congress police man woman dead death kill shooting chicago year first'.split(' '));

const CALENDAR = new Set('christma eve day holiday week weekend killed kill'.split(' '));  // too common to name a subject

/** The distinctive words of a headline (the same rule as the ingest's clustering). */
function words(title: string): Set<string> {
  const out = new Set<string>();
  for (let w of title.toLowerCase().replace(/’/g, "'").replace(/'s\b/g, '').match(/[a-z0-9]+/g) ?? []) {
    if (STOPWORDS.has(w)) continue;
    if (w.length > 3 && w.endsWith('s') && !w.endsWith('ss')) w = w.slice(0, -1);
    if (w.length >= 3 || /^\d+$/.test(w)) out.add(w);
  }
  return out;
}

// Places of several words are one name: Los Angeles schools and the Los Angeles mayor do not share a subject for that alone.
const PLACES = ['Los Angeles', 'Las Vegas', 'San Francisco', 'San Diego', 'San Antonio', 'San Jose', 'Kansas City', 'Salt Lake City',
  'North Carolina', 'South Carolina', 'North Dakota', 'South Dakota', 'West Virginia', 'Rhode Island', 'Puerto Rico', 'South Korea',
  'North Korea', 'South Africa', 'Saudi Arabia', 'Sri Lanka', 'Hong Kong', 'United States', 'United Kingdom', 'Middle East',
  'West Bank', 'Tel Aviv', 'Costa Rica', 'Wall Street', 'Silicon Valley'].map((p) => [...words(p)]);

/** What is already on For you, so one story is shown once. Looser than the ingest's clustering on purpose: a wrong match only
 * leaves a story to its topic tab, while a miss repeats it on the page. */
export interface Seen {
  has(s: Story): boolean;
  near(s: Story): boolean;  // same subject, a looser test than `has`: the briefing is only five stories
  add(s: Story): void;
}

/** An empty `Seen`. With `feed`, adding a clustered story remembers every outlet's headline for it, not just the lead's. */
export function seenStories(feed?: Feed): Seen {
  const ids = new Set<string>();
  const headlines: Set<string>[] = [];
  const headlinesOf = (s: Story) => {
    const others = s.cluster ? (feed?.items.filter((i) => i.cluster === s.cluster?.id) ?? []) : [];
    return [s.item, ...others].map((i) => words(i.title));
  };
  const alike = (a: Set<string>, b: Set<string>) => {
    const shared = [...a].filter((w) => b.has(w));
    return shared.length >= SAME_SHARED && shared.length >= SAME_CONTAINED * Math.min(a.size, b.size) && shared.filter((w) => !STOCK.has(w)).length >= SAME_OWN;
  };
  const names = (w: string) => !STOCK.has(w) && !CALENDAR.has(w) && !/^\d+$/.test(w);
  const subject = (a: Set<string>, b: Set<string>) => {
    const shared = new Set([...a].filter((w) => b.has(w) && names(w)));
    for (const [first, ...rest] of PLACES) {
      if (first && shared.has(first) && rest.every((w) => shared.has(w))) rest.forEach((w) => shared.delete(w));
    }
    return shared.size >= SAME_OWN;
  };
  const matches = (s: Story, test: typeof alike) => headlinesOf(s).some((a) => headlines.some((b) => test(a, b)));
  return {
    has(s) {
      return ids.has(s.item.id) || matches(s, alike);
    },
    near(s) {
      return matches(s, subject);
    },
    add(s) {
      ids.add(s.item.id);
      headlines.push(...headlinesOf(s));
    },
  };
}

/** The daily briefing: up to `size` stories from the last day. The hottest story of each topic (see `heat`) is chosen first (so
 *  it is not all one topic), then the hottest of what is left; the result is listed hottest first.
 *  A story like one already in `seen`, or on the same subject (two distinctive headline words in common), is passed over,
 *  and the chosen ones are added to it. */
export function briefing(list: Story[], now: Date, size = 5, seen: Seen = seenStories()): Story[] {
  const best = byHeat(now);
  const ranked = [...recentOnly(list, now)].sort(best);
  const picked: Story[] = [];
  const topics = new Set<Topic>();
  for (const onePerTopic of [true, false]) {
    for (const s of ranked) {
      if (picked.length >= size || (onePerTopic && topics.has(storyTopic(s))) || seen.has(s) || seen.near(s)) continue;
      picked.push(s);
      topics.add(storyTopic(s));
      seen.add(s);
    }
  }
  return picked.sort(best);
}

export const CATCH_UP_SIZE = 5;
export const CATCH_UP_MIN = 3;  // fewer than this is not worth a card

/** The rows of a card already chosen, in their order. An id is followed to its story even when another article now leads it; one
 *  no longer on screen (dropped from the feed, hidden or muted) is left out. */
function chosenRows(feed: Feed, list: Story[], ids: string[]): Story[] {
  const clusterOf = new Map(feed.items.map((i) => [i.id, i.cluster]));
  const found = ids.flatMap((id) => {
    const cluster = clusterOf.get(id);
    return list.find((s) => s.item.id === id || (cluster !== undefined && s.cluster?.id === cluster)) ?? [];
  });
  return [...new Set(found)];
}

/** "Catch me up": up to CATCH_UP_SIZE stories that two or more outlets cover and that began between the last visit (`card.since`) and
 *  the start of this one (`card.at`), most outlets first (ties: newest), passing over any like one in `seen`. A story begins with its
 *  earliest article in the feed, so an old one with a new lead is not new. Fewer than CATCH_UP_MIN is an empty list. `seen` is added
 *  to even then, so pass a throwaway one. Once the card has its `ids`, those are the rows. */
export function catchUp(feed: Feed, list: Story[], card: CatchCard, seen: Seen = seenStories()): Story[] {
  if (card.ids) return chosenRows(feed, list, card.ids);
  const began = new Map<string, number>();
  for (const i of feed.items) {
    const at = Date.parse(i.published);
    if (i.cluster && !Number.isNaN(at)) began.set(i.cluster, Math.min(at, began.get(i.cluster) ?? at));
  }
  const isNew = (s: Story) => {
    const first = (s.cluster ? began.get(s.cluster.id) : undefined) ?? Date.parse(s.item.published);
    return first > card.since && first <= card.at;
  };
  const ranked = list
    .filter((s) => s.sources > 1 && isNew(s))
    .sort((a, b) => b.sources - a.sources || b.item.published.localeCompare(a.item.published));
  const picked: Story[] = [];
  for (const s of ranked) {
    if (picked.length >= CATCH_UP_SIZE) break;
    if (seen.has(s)) continue;
    picked.push(s);
    seen.add(s);
  }
  return picked.length >= CATCH_UP_MIN ? picked : [];
}

/** The other articles in the lead story's cluster ("Full coverage"), best three, one per source. */
export function coverage(feed: Feed, story: Story, limit = 3): Item[] {
  if (!story.cluster) return [];
  const byId = new Map(feed.items.map((i) => [i.id, i]));
  const seen = new Set([story.item.source]);
  const out: Item[] = [];
  for (const id of story.cluster.items) {
    const item = byId.get(id);
    if (!item || seen.has(item.source)) continue;
    seen.add(item.source);
    out.push(item);
    if (out.length >= limit) break;
  }
  return out;
}

/** `list` without the top story (and the rest of its cluster), so it is not shown twice on one screen. */
function withoutTop(list: Story[], top: Story | undefined): Story[] {
  return list.filter((s) => s.item.id !== top?.item.id && !(top?.cluster && s.cluster?.id === top.cluster.id));
}

/** The For You sections, in order. A section is a topic, or one sub-topic of a topic (US Politics); a topic's own section leaves out
 * a sub-topic that has a section of its own (`except`, owned by the section `exceptBy`), so no story shows twice (with no `exceptBy`, the sub-topic is always left out: its stories live in their own chip view); when that section is hidden the
 * stories fall back into the topic's own section instead of disappearing. */
export interface SectionDef { key: string; topic: Topic; color: string; label?: string; sub?: string; except?: string; exceptBy?: string; exceptAi?: boolean; route?: string; view?: HomeView }
export const SECTION_TOPICS: SectionDef[] = [
  { key: 'us', topic: 'us', color: '#5b86c9', except: 'politics', exceptBy: 'us-politics' },
  { key: 'us-politics', topic: 'us', color: '#c0392b', label: 'US Politics', sub: 'politics', view: 'politics' },
  { key: 'chicago', topic: 'chicago', color: '#1f8a70', route: '#/discovery/chicago' },
  { key: 'world', topic: 'world', color: '#3fb6a8' },
  { key: 'india', topic: 'india', color: '#e0a53f' },
  { key: 'tech', topic: 'tech', color: '#8a6fe0', except: 'linux', exceptAi: true },  // Linux and AI news have their own views under the Tech chip, not here
  { key: 'business', topic: 'business', color: '#c97aa8' },
];
export const PER_SECTION = 3;  // the lead plus two more
export const SECTION_KEYS: string[] = SECTION_TOPICS.map((d) => d.key);

/** The heading of a For You section. */
export function sectionLabel(def: SectionDef): string {
  return def.label ?? topicLabel(def.topic);
}

/** Every section key in the order the user chose: unknown keys are dropped, and a section the order does not mention (a new one)
 * goes right after the section that precedes it by default, so with no saved order this is the default order. */
export function orderedKeys(order: string[] = []): string[] {
  const keys = [...new Set(order.filter((k) => SECTION_KEYS.includes(k)))];
  SECTION_TOPICS.forEach((d, i) => {
    if (keys.includes(d.key)) return;
    const prev = SECTION_TOPICS[i - 1];
    keys.splice(prev ? keys.indexOf(prev.key) + 1 : 0, 0, d.key);
  });
  return keys;
}

/** `keys` with `key` one place earlier (-1) or later (1); unchanged at either end. */
export function movedKey(keys: string[], key: string, by: -1 | 1): string[] {
  const at = keys.indexOf(key);
  const to = at + by;
  if (at < 0 || to < 0 || to >= keys.length) return keys;
  const out = [...keys];
  [out[at], out[to]] = [out[to] as string, out[at] as string];
  return out;
}

export interface Section {
  key: string;
  topic: Topic;
  view?: HomeView;  // the chip "See all" opens when it is not the section's topic (US Politics: the Politics chip)
  route?: string;  // where "See all" goes when the section has no tab of its own (US Politics, Chicago)
  label: string;
  color: string;
  lead: Story;
  more: Story[];
  total: number;  // stories in the list "See all" opens, so it can say how many
}

/** Up to PER_SECTION stories of `here` unlike anything in `seen`: the newest with a picture (else the newest) first, then the
 * newest from outlets the section does not have yet, then the newest of the rest. After the first, they are listed newest first. */
function pickDistinct(here: Story[], seen: Seen): Story[] {
  const picked: Story[] = [];
  const outlets = new Set<string>();
  const pictured = here.filter((s) => leadPicture(s.item));
  for (const [from, newOutlet] of [[pictured, true], [here, true], [here, false]] as const) {
    for (const s of from) {
      if (picked.length >= (from === pictured ? 1 : PER_SECTION) || (newOutlet && outlets.has(s.item.source)) || seen.has(s)) continue;
      picked.push(s);
      outlets.add(s.item.source);
      seen.add(s);
    }
  }
  const [lead, ...more] = picked;
  return lead ? [lead, ...more.sort((a, b) => b.item.published.localeCompare(a.item.published))] : [];  // the "new" divider needs newest first
}

/** For You, grouped by topic: in each, a lead (the newest story that has a picture, else the newest) and the next few.
 * `list` is newest first. A story like the top story, one in `seen` (the briefing) or one in an earlier section is left out,
 * so nothing appears twice. `hidden` section keys are left out and `order` (section keys) sets the order; the defaults are all
 * shown in SECTION_TOPICS order. */
export function sections(list: Story[], top: Story | undefined, hidden: string[] = [], order: string[] = [], seen: Seen = seenStories()): Section[] {
  if (top) seen.add(top);
  const rest = withoutTop(list, top);
  const defs = orderedKeys(order).flatMap((k) => SECTION_TOPICS.filter((d) => d.key === k && !hidden.includes(k)));
  const shown = new Set(defs.map((d) => d.key));
  return defs.flatMap(({ key, topic, color, label, sub, except, exceptBy, exceptAi, route, view }) => {
    const leftOut = except !== undefined && (exceptBy === undefined || shown.has(exceptBy));  // its sub-topic has a section of its own on screen
    const here = rest.filter((s) => s.item.topic === topic && (sub === undefined || s.item.subtopic === sub) && !(leftOut && s.item.subtopic === except) && !(exceptAi && s.ai));
    const [lead, ...more] = pickDistinct(here, seen);
    if (!lead) return [];
    const total = sub === undefined && !route ? rest.filter((s) => s.item.topic === topic && !(topic === 'us' && s.item.subtopic === 'politics')).length : here.length;  // Tech's "All" has the left-out sub-topics too; US General has no politics
    return [{ key, topic, route, view, label: label ?? topicLabel(topic), color, lead, more, total }];
  });
}

/** Everything For You shows apart from Following: the top story, "catch me up" (when `card` is given), the briefing and the sections,
 * chosen together so a story shows once. `seen` holds all of them, so "Just in" can leave them out too. */
export function forYou(feed: Feed, list: Story[], now: Date, hidden: string[] = [], order: string[] = [], card?: CatchCard): { lead: Story | undefined; caughtUp: Story[]; brief: Story[]; grouped: Section[]; seen: Seen } {
  const seen = seenStories(feed);
  let caughtUp: Story[] = [];
  let lead: Story | undefined;
  if (card?.ids) {  // the rows are settled, so the top story is the one that has to give way
    caughtUp = catchUp(feed, list, card);
    for (const s of caughtUp) seen.add(s);
    lead = topStory(list.filter((s) => !seen.has(s)), now);
    if (lead) seen.add(lead);
  } else {
    lead = topStory(list, now);
    if (lead) seen.add(lead);
    if (card) {
      const own = seenStories(feed);  // apart from `seen`: a list too short to show must not take stories away from the rest of the page
      if (lead) own.add(lead);
      caughtUp = catchUp(feed, list, card, own);
      for (const s of caughtUp) seen.add(s);
    }
  }
  const brief = briefing(list, now, 5, seen);
  return { lead, caughtUp, brief, grouped: sections(list, lead, hidden, order, seen), seen };
}

export type Route = { kind: 'home' } | { kind: 'local' } | { kind: 'discovery'; sub: string } | { kind: 'sports'; sub?: string } | { kind: 'films'; sub?: string } | { kind: 'markets' } | { kind: 'settings' } | { kind: 'quote'; id: string } | { kind: 'story'; id: string } | { kind: 'read'; id: string };

const REMOVED_SUBTOPICS: ReadonlySet<string> = new Set(['gadgets', 'health', 'opinion']);  // no longer collected: an old link opens For you

/** The screen named by the URL hash: "#/story/<cluster id>", "#/read/<item id>" (opens the publisher's page), "#/local", "#/discovery/<sub-topic>", "#/sports", "#/sports/<sub-topic>", "#/films", "#/films/<sub-topic>", "#/markets", "#/settings", "#/quote/<symbol>", anything else is the home screen. */
export function parseRoute(hash: string): Route {
  if (hash === '#/local') return { kind: 'local' };
  const d = /^#\/discovery\/([a-z0-9-]{1,30})$/.exec(hash);
  if (d?.[1]) return REMOVED_SUBTOPICS.has(d[1]) ? { kind: 'home' } : { kind: 'discovery', sub: d[1] };
  if (hash === '#/sports') return { kind: 'sports' };
  const sp = /^#\/sports\/([a-z0-9-]{1,30})$/.exec(hash);
  if (sp?.[1]) return { kind: 'sports', sub: sp[1] };
  if (hash === '#/films') return { kind: 'films' };
  const fl = /^#\/films\/([a-z0-9-]{1,30})$/.exec(hash);
  if (fl?.[1]) return { kind: 'films', sub: fl[1] };
  if (hash === '#/markets') return { kind: 'markets' };
  if (hash === '#/settings') return { kind: 'settings' };
  const q = /^#\/quote\/(.{1,40})$/.exec(hash);
  if (q?.[1]) {
    try {
      const id = decodeURIComponent(q[1]);
      if (/^[A-Za-z0-9^][A-Za-z0-9.^=_-]{0,14}$/.test(id)) return { kind: 'quote', id: id.toUpperCase() };
    } catch {
      return { kind: 'home' };  // a malformed escape
    }
    return { kind: 'home' };
  }
  const m = /^#\/(story|read)\/([A-Za-z0-9_-]{1,64})$/.exec(hash);
  if (!m?.[2]) return { kind: 'home' };
  return m[1] === 'story' ? { kind: 'story', id: m[2] } : { kind: 'read', id: m[2] };
}

const SUBTOPIC_LABELS: Record<string, string> = { nfl: 'NFL', world: 'World News', linux: 'Linux', science: 'Science and Space', bollywood: 'Bollywood', south: 'South Cinema', hollywood: 'Hollywood', politics: 'US Politics', chicago: 'Chicago' };

/** A sub-topic id ("cricket") as a title ("Cricket"). */
export function subtopicLabel(id: string): string {
  return SUBTOPIC_LABELS[id] ?? id.charAt(0).toUpperCase() + id.slice(1);
}

/** The sub-topic a story belongs to: the feed's own tag, or "world" for any world story (the world feeds carry no tag), so
 * World News can be followed like the others. */
export function subtopicOf(item: Item): string | undefined {
  return item.subtopic ?? (item.topic === 'world' ? 'world' : undefined);
}

export const JUST_IN = 5;
const JUST_IN_PER_SOURCE = 2;  // so one outlet's burst cannot fill "Just in"

/** For you's last block: the newest stories of the last day that are not already on the page (`onForYou`, from `forYou`),
 * at most JUST_IN_PER_SOURCE from one source. `list` is newest first. `taken` holds anything else on the page (followed topics)
 * and gathers the picks, so two outlets' copies of one event are not both listed. */
export function justIn(list: Story[], now: Date, onForYou: Seen, taken: Seen = seenStories()): Story[] {
  const perSource = new Map<string, number>();
  const out: Story[] = [];
  for (const s of recentOnly(list, now)) {
    if (out.length >= JUST_IN) break;
    const n = perSource.get(s.item.source) ?? 0;
    if (n >= JUST_IN_PER_SOURCE || onForYou.has(s) || taken.has(s)) continue;  // asked last: the headline comparison is the costly part
    taken.add(s);
    perSource.set(s.item.source, n + 1);
    out.push(s);
  }
  return out;
}

/** Where a sub-topic's list lives: sports sub-topics in the Sports tab, film ones in the Films tab, the rest on a page of their own. */
export function subtopicRoute(topic: string, sub: string): string {
  if (topic === 'entertainment') return `#/films/${sub}`;
  return topic === 'sports' ? `#/sports/${sub}` : `#/discovery/${sub}`;
}

/** The sub-topics of `list` (newest first) with a story each, most stories first: the Sports tab's chips. */
export function subtopicsOf(list: Story[]): string[] {
  const counts = new Map<string, number>();
  for (const s of list) if (s.item.subtopic) counts.set(s.item.subtopic, (counts.get(s.item.subtopic) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([id]) => id);
}

/** The Films tab's order: South Cinema first, then Bollywood, then Hollywood. */
export const FILM_ORDER = ['south', 'bollywood', 'hollywood'];

/** `subs` in `order` first, then any others in their given order. */
export function inOrder(subs: string[], order: string[]): string[] {
  const rank = (id: string) => (order.includes(id) ? order.indexOf(id) : order.length);
  return [...subs].sort((a, b) => rank(a) - rank(b));
}

/** The Sports tab's order, always: NFL, Cricket, Tennis. */
export const SPORTS_ORDER = ['nfl', 'cricket', 'tennis'];

export interface SportSection {
  sub: string;
  label: string;
  color: string;
  lead: Story;
  more: Story[];
  total: number;
}

const SPORT_COLORS = new Map<string, string>([['nfl', '#5b86c9'], ['cricket', '#3fb6a8'], ['tennis', '#e0a53f'], ['bollywood', '#e0743f'], ['south', '#d9788b'], ['hollywood', '#a98bd9']]);  // the Films tab reuses these sections

/** The Sports tab's sections, one per sport: the story with a picture leads, then up to two more, most stories first. A story
 * without a sub-topic is left out. */
export function sportSections(list: Story[]): SportSection[] {
  return inOrder(subtopicsOf(list), SPORTS_ORDER).flatMap((sub) => {
    const here = list.filter((s) => s.item.subtopic === sub);
    const lead = here.find((s) => leadPicture(s.item)) ?? here[0];
    if (!lead) return [];
    return [{ sub, label: subtopicLabel(sub), color: SPORT_COLORS.get(sub) ?? '#8a8f98', lead, more: here.filter((s) => s !== lead).slice(0, PER_SECTION - 1), total: here.length }];
  });
}

/** The sports stories whose headline names a followed team, newest first (`list` is newest first already). */
export function teamStories(list: Story[], matches: ((text: string) => boolean) | null): Story[] {
  return matches ? list.filter((s) => matches(s.item.title)) : [];
}

/** Where one article leads: the publisher's page, or (no usable link) "#/read/<id>", which shows a "no link" notice. */
export function itemLink(item: Item): string {
  const url = safeUrl(item.url);
  return url === '#' ? `#/read/${item.id}` : url;
}

/** Where a story leads: the Story screen when several sources cover it, otherwise straight to the publisher's page. */
export function storyLink(story: Story): string {
  return story.cluster && story.sources > 1 ? `#/story/${story.cluster.id}` : itemLink(story.item);
}

export interface StoryPage {
  cluster: Cluster;
  items: Item[];
  sources: number;  // distinct sources among the articles actually present
  related: Story[];
}

/** The Story screen's coverage heading. `sources` counts distinct outlets; when an outlet has several articles in the story
 * the rows outnumber it, so the heading says both ("3 articles from 2 sources") and never contradicts the list. */
export function coverageHeading(sources: number, articles: number): string {
  const s = `${sources} ${sources === 1 ? 'source' : 'sources'}`;
  return articles > sources ? `${articles} articles from ${s}` : `Coverage from ${s}`;
}

/** Everything the Story screen shows: the articles in the cluster (newest first) and a few other stories on the topic. */
export function storyPage(feed: Feed, clusterId: string, relatedLimit = 3): StoryPage | undefined {
  const cluster = feed.clusters.find((c) => c.id === clusterId);
  if (!cluster) return undefined;
  const items = feed.items.filter((i) => i.cluster === clusterId).sort((a, b) => b.published.localeCompare(a.published));
  if (items.length === 0) return undefined;
  const pool = collect(feed, cluster.topic).filter((s) => s.cluster?.id !== clusterId);
  const mine = collect(feed, cluster.topic).find((s) => s.cluster?.id === clusterId);
  const same = pool.filter((s) => !mine || chipOf(s) === chipOf(mine));
  const related = [...same, ...pool.filter((s) => !same.includes(s))].slice(0, relatedLimit);  // the story's own chip first, then the rest of the topic if it is small
  return { cluster, items, sources: new Set(items.map((i) => i.source)).size, related };
}

/** Which chip a story is listed in, so a story's related stories come from its own chip first: a politics story gets politics stories, a
 * US news story gets the rest of US; a Technology story is AI, Linux or neither (a Linux AI story counts as AI). */
function chipOf(s: Story): string {
  if (s.item.topic === 'us') return s.item.subtopic === 'politics' ? 'politics' : 'us';
  if (s.item.topic === 'tech') return s.ai ? 'ai' : s.item.subtopic === 'linux' ? 'linux' : 'tech';
  return s.item.topic;
}
