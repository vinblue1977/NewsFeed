import { describe, expect, it } from 'vitest';

import { isAi, CORNER_ROUTES, FILM_ORDER, SECTION_KEYS, movedKey, orderedKeys, sectionLabel, SECTION_TOPICS, inOrder, TOPICS, briefing, badgeColor, imageSrc, sections, subtopicsOf, subtopicRoute, coverage, initial, parseFeed, parseRoute, storyLink, storyPage, coverageHeading, isStale, shouldRetryStale, safeUrl, splitRecent, discovery, sportSections, teamStories, byBreaking, mixSources, leadOf, leadPicture, timeBuckets, subtopicOf, subtopicLabel, stories, timeAgo, topicLabel, topStory, seenStories, heat, outletsLine, catchUp, forYou, CATCH_UP_SIZE } from './feed';
import { withoutMuted } from './mute';
import { withoutSources } from './settings';
import type { Feed, Item } from './types';
import type { Story } from './feed';

const NOW = new Date('2026-11-13T12:00:00Z');
const item = (id: string, over: Partial<Item> = {}): Item => ({
  id, title: `T${id}`, url: `https://e.com/${id}`, summary: '', published: '2026-11-13T11:00:00+00:00', source: `S${id}`, topic: 'us', ...over,
});
const feed: Feed = {
  generated: '2026-11-13T11:50:00+00:00',
  items: [
    item('a', { cluster: 'c1', published: '2026-11-13T10:00:00+00:00' }),
    item('b', { cluster: 'c1', published: '2026-11-13T10:30:00+00:00' }),
    item('c', { cluster: 'c1', source: 'Sa' }),
    item('d', { topic: 'world', published: '2026-11-13T11:30:00+00:00' }),
    item('e', { topic: 'tech', cluster: 'c2', published: '2026-11-10T11:30:00+00:00' }),
  ],
  clusters: [
    { id: 'c1', title: 'x', topic: 'us', lead: 'a', published: '', sources: 3, items: ['a', 'b', 'c', 'zz'] },
    { id: 'c2', title: 'y', topic: 'tech', lead: 'e', published: '', sources: 1, items: ['e'] },
  ],
};

describe('feed helpers', () => {
  it('formats relative time', () => {
    expect(timeAgo('2026-11-13T11:59:50Z', NOW)).toBe('1 min ago');
    expect(timeAgo('2026-11-13T11:15:00Z', NOW)).toBe('45 min ago');
    expect(timeAgo('2026-11-13T11:00:10Z', NOW)).toBe('59 min ago');
    expect(timeAgo('2026-11-13T10:30:00Z', NOW)).toBe('1 h ago');
    expect(timeAgo('2026-11-12T12:20:00Z', NOW)).toBe('23 h ago');
    expect(timeAgo('2026-11-13T09:00:00Z', NOW)).toBe('3 h ago');
    expect(timeAgo('2026-11-10T12:00:00Z', NOW)).toBe('3 d ago');
    expect(timeAgo('2026-11-14T12:00:00Z', NOW)).toBe('1 min ago');
    expect(timeAgo('nonsense', NOW)).toBe('');
  });

  it('only links to web URLs', () => {
    expect(safeUrl('https://e.com/x')).toBe('https://e.com/x');
    expect(safeUrl(['java', 'script:alert(1)'].join(''))).toBe('#');
    expect(safeUrl('not a url')).toBe('#');
  });

  it('retries only for a missing or stale feed, and only while the budget lasts', () => {
    expect(shouldRetryStale(undefined, NOW, 0, 3)).toBe(true);
    expect(shouldRetryStale('2026-11-13T11:00:00Z', NOW, 0, 3)).toBe(false);
    expect(shouldRetryStale('2026-11-12T00:00:00Z', NOW, 2, 3)).toBe(true);
    expect(shouldRetryStale('2026-11-12T00:00:00Z', NOW, 3, 3)).toBe(false);
    expect(shouldRetryStale(undefined, NOW, 3, 3)).toBe(false);
  });

  it('detects a stale feed', () => {
    expect(isStale('2026-11-13T11:00:00Z', NOW)).toBe(false);
    expect(isStale('2026-11-13T08:00:00Z', NOW)).toBe(true);
  });

  it('labels, badges and validates', () => {
    expect(topicLabel('tech')).toBe('Technology');
    expect(topicLabel('zzz')).toBe('zzz');
    expect(badgeColor('NPR')).toBe(badgeColor('NPR'));
    expect(initial(' npr')).toBe('N');
    expect(initial('')).toBe('?');
    expect(parseFeed(feed)?.items).toHaveLength(5);
    expect(parseFeed({ items: [] })).toBeUndefined();
    expect(parseFeed(null)).toBeUndefined();
  });

  it('drops malformed items and clusters instead of failing', () => {
    const bad = { ...feed, items: [...feed.items, { id: 'x' }, null, { ...feed.items[0], source: null }], clusters: [...feed.clusters, { id: 'k' }, 7] };
    const parsed = parseFeed(bad);
    expect(parsed?.items).toHaveLength(5);
    expect(parsed?.clusters).toHaveLength(2);
  });

  it('shows one story per cluster, newest first, filtered by topic', () => {
    expect(stories(feed, 'all').map((s) => s.item.id)).toEqual(['d', 'a', 'e']);
    expect(stories(feed, 'world').map((s) => s.item.id)).toEqual(['d']);
    expect(stories(feed, 'us')[0]?.sources).toBe(3);
  });

  it('falls back to another member when the lead is missing or in another topic', () => {
    const noLead: Feed = { ...feed, items: feed.items.filter((i) => i.id !== 'a') };
    expect(stories(noLead, 'us').map((s) => s.item.id)).toEqual(['c']);
    const mixed: Feed = { ...feed, items: feed.items.map((i) => (i.id === 'a' ? { ...i, topic: 'world' as const } : i)) };
    expect(stories(mixed, 'us').map((s) => s.item.id)).toEqual(['c']);
    const unknown: Feed = { ...feed, clusters: [] };
    expect(stories(unknown, 'all').map((s) => s.item.id)).toEqual(['d', 'c', 'e']);
  });

  it('picks the best-covered recent story as the lead', () => {
    const list = stories(feed, 'all');
    expect(topStory(list, NOW)?.item.id).toBe('a');
    expect(topStory(stories(feed, 'tech'), NOW)).toBeUndefined();
  });

  it('lets a big story give way to a fresher one as it ages, and prefers a story several sources cover', () => {
    const at = (id: string, hoursAgo: number, sources: number) => ({ item: item(id, { published: new Date(NOW.getTime() - hoursAgo * 3600_000).toISOString() }), cluster: undefined, sources });
    const big = at('big', 15, 7);  // 6 (the cap) halved 2.5 times: about 1.06
    const fresh = at('fresh', 2, 3);  // 3 at 2 hours: about 2.38
    expect(topStory([big, fresh], NOW)?.item.id).toBe('fresh');
    expect(topStory([at('bigNow', 1, 7), fresh], NOW)?.item.id).toBe('bigNow');
    expect(topStory([at('alone', 0, 1), at('cooled', 20, 7)], NOW)?.item.id).toBe('cooled');  // hotter (1 vs 0.6), but one source never leads while a covered story is there
    expect(heat(at('x', 0, 40), NOW)).toBe(6);
    expect(heat({ ...big, item: item('bad', { published: 'never' }) }, NOW)).toBe(-Infinity);
  });

  it('only picks a lead from the last 24 hours: not an old, future-dated or unreadable story', () => {
    const at = (id: string, published: string) => ({ item: item(id, { published }), cluster: undefined, sources: 1 });
    expect(topStory([at('bad', 'sometime yesterday'), at('old', '2026-11-12T11:59:59+00:00')], NOW)).toBeUndefined();
    expect(topStory([at('edge', '2026-11-12T12:00:01+00:00')], NOW)?.item.id).toBe('edge');
    expect(topStory([at('future', '2026-11-14T09:00:00+00:00')], NOW)?.item.id).toBe('future');  // a clock slip counts as just now
  });

  it('a news tab lists only the stories that belong to it: a story with members in two topics shows in one tab', () => {
    const two: Feed = {
      generated: '2026-11-13T11:50:00+00:00',
      items: [item('w', { topic: 'world', cluster: 'cx' }), item('t', { topic: 'tech', cluster: 'cx' }), item('u', { topic: 'tech' })],
      clusters: [{ id: 'cx', title: 'X', topic: 'world', lead: 'w', published: '2026-11-13T11:00:00+00:00', sources: 2, items: ['w', 't'] }],
    };
    expect(stories(two, 'world').map((s) => s.item.id)).toEqual(['w']);
    expect(stories(two, 'tech').map((s) => s.item.id)).toEqual(['u']);  // not the world story's tech member
    expect(stories(two, 'all').map((s) => s.item.id).sort()).toEqual(['u', 'w']);
  });

  it('lists coverage from other sources only', () => {
    const lead = stories(feed, 'us')[0];
    if (!lead) throw new Error('no lead');
    expect(coverage(feed, lead).map((i) => i.id)).toEqual(['b']);
    expect(coverage(feed, { item: item('q'), cluster: undefined, sources: 1 })).toEqual([]);
  });

  it('reads the route from the URL hash', () => {
    expect(parseRoute('#/local')).toEqual({ kind: 'local' });
    expect(parseRoute('#/discovery')).toEqual({ kind: 'discovery' });
    expect(parseRoute('#/sports')).toEqual({ kind: 'sports' });
    expect(parseRoute('#/sports/nba')).toEqual({ kind: 'sports', sub: 'nba' });
    expect(parseRoute('#/sports/NBA!')).toEqual({ kind: 'home' });
    expect(parseRoute('#/discovery/cricket')).toEqual({ kind: 'discovery', sub: 'cricket' });
    expect(parseRoute('#/discovery/Bad Thing')).toEqual({ kind: 'home' });
    expect(parseRoute('#/markets')).toEqual({ kind: 'markets' });
    expect(parseRoute('#/settings')).toEqual({ kind: 'settings' });
    expect(parseRoute('#/quote/NVDA')).toEqual({ kind: 'quote', id: 'NVDA' });
    expect(parseRoute('#/quote/%5EGSPC')).toEqual({ kind: 'quote', id: '^GSPC' });
    for (const bad of ['#/quote/', '#/quote/has space', '#/quote/%E0%A4%A', '#/quote/' + 'A'.repeat(41)]) expect(parseRoute(bad)).toEqual({ kind: 'home' });
    expect(parseRoute('#/markets/x')).toEqual({ kind: 'home' });
    expect(parseRoute('')).toEqual({ kind: 'home' });
    expect(parseRoute('#')).toEqual({ kind: 'home' });
    expect(parseRoute('#/story/c1')).toEqual({ kind: 'story', id: 'c1' });
    expect(parseRoute('#/story/')).toEqual({ kind: 'home' });
    expect(parseRoute('#/story/a/b')).toEqual({ kind: 'home' });
    expect(parseRoute('#/story/<script>')).toEqual({ kind: 'home' });
    expect(parseRoute('#/read/abc_1')).toEqual({ kind: 'read', id: 'abc_1' });
    expect(parseRoute('#/read/a b')).toEqual({ kind: 'home' });
    expect(parseRoute('#/other/abc')).toEqual({ kind: 'home' });
  });

  it('links a multi-source story to its screen and a single-source one straight to the publisher', () => {
    const [multi] = stories(feed, 'us');
    if (!multi) throw new Error('no story');
    expect(storyLink(multi)).toBe('#/story/c1');
    const one = item('x');
    expect(storyLink({ item: one, cluster: undefined, sources: 1 })).toBe(safeUrl(one.url));
    expect(storyLink({ item: { ...one, url: 'data:text/html,x' }, cluster: undefined, sources: 1 })).toBe('#/read/x');  // no usable link
  });

  it('builds the story page: cluster articles newest first, and related stories from the topic', () => {
    const page = storyPage(feed, 'c1');
    expect(page?.items.map((i) => i.id)).toEqual(['c', 'b', 'a']);
    expect(page?.related).toEqual([]);
    expect(page?.sources).toBe(2);  // the cluster says 3, but the articles present come from only 2 distinct sources
    const more: Feed = { ...feed, items: [...feed.items, item('r1'), item('r2', { published: '2026-11-13T09:00:00+00:00' })] };
    expect(storyPage(more, 'c1', 1)?.related.map((s) => s.item.id)).toEqual(['r1']);
    expect(storyPage(feed, 'nope')).toBeUndefined();
    expect(storyPage({ ...feed, items: [] }, 'c1')).toBeUndefined();
  });

  it('takes related stories from the same chip as the story first, then fills from the rest of the topic', () => {
    const us: Feed = {
      generated: '2026-11-13T11:50:00+00:00',
      items: [
        item('p1', { cluster: 'cp', subtopic: 'politics' }), item('p2', { cluster: 'cp', subtopic: 'politics', source: 'Sp2' }),
        item('q', { subtopic: 'politics', published: '2026-11-13T10:00:00+00:00' }), item('n', { published: '2026-11-13T09:00:00+00:00' }),
        item('m', { cluster: 'cn', published: '2026-11-13T08:00:00+00:00' }), item('m2', { cluster: 'cn', source: 'Sm2', published: '2026-11-13T08:30:00+00:00' }),
      ],
      clusters: [
        { id: 'cp', title: 'p', topic: 'us', lead: 'p1', published: '', sources: 2, items: ['p1', 'p2'] },
        { id: 'cn', title: 'n', topic: 'us', lead: 'm2', published: '', sources: 2, items: ['m', 'm2'] },
      ],
    };
    expect(storyPage(us, 'cp', 1)?.related.map((s) => s.item.id)).toEqual(['q']);  // a politics story: politics first
    expect(storyPage(us, 'cn', 1)?.related.map((s) => s.item.id)).toEqual(['n']);  // a US news story: the rest of US, not politics
    expect(storyPage(us, 'cp')?.related.map((s) => s.item.id)).toEqual(['q', 'n', 'm2']);  // only one more politics story, so the page fills up from US
    expect(stories(us, 'politics').map((s) => s.item.id).sort()).toEqual(['p1', 'q']);  // a clustered story counts once, by its lead
    expect(stories(us, 'us').map((s) => s.item.id).sort()).toEqual(['m2', 'n']);
  });

  it('keeps related Technology stories in the same chip: AI with AI, Linux with Linux, the rest with the rest', () => {
    const tech = (id: string, title: string, over: Partial<Item> = {}): Item => item(id, { topic: 'tech', title, published: '2026-11-13T09:00:00+00:00', ...over });
    const feed2: Feed = {
      generated: '2026-11-13T11:50:00+00:00',
      items: [
        tech('a1', 'OpenAI ships a model', { cluster: 'ca', source: 'Sa1' }), tech('a2', 'Claude gets memory', { cluster: 'ca', source: 'Sa2' }),
        tech('a3', 'AI in your pocket', { subtopic: 'linux' }), tech('a4', 'GPT-6 explained'),
        tech('g1', 'Best TV panels', { subtopic: 'linux', cluster: 'cg', source: 'Sg1' }), tech('g2', 'TV panels compared', { subtopic: 'linux', cluster: 'cg', source: 'Sg2' }),
        tech('g3', 'New soundbar tested', { subtopic: 'linux' }),
        tech('t1', 'A new chip design', { cluster: 'ct', source: 'St1' }), tech('t2', 'Chip design explained', { cluster: 'ct', source: 'St2' }), tech('t3', 'A new compiler release'),
      ],
      clusters: [
        { id: 'ca', title: 'a', topic: 'tech', lead: 'a1', published: '', sources: 2, items: ['a1', 'a2'] },
        { id: 'cg', title: 'g', topic: 'tech', lead: 'g1', published: '', sources: 2, items: ['g1', 'g2'] },
        { id: 'ct', title: 't', topic: 'tech', lead: 't1', published: '', sources: 2, items: ['t1', 't2'] },
      ],
    };
    expect(storyPage(feed2, 'ca', 2)?.related.map((s) => s.item.id).sort()).toEqual(['a3', 'a4']);  // AI stories, the Linux-tagged one too
    expect(storyPage(feed2, 'cg', 1)?.related.map((s) => s.item.id)).toEqual(['g3']);  // the other Linux story, not an AI one
    expect(storyPage(feed2, 'ct', 1)?.related.map((s) => s.item.id)).toEqual(['t3']);  // the plain Technology story
  });

  it('falls back to the whole topic when the story is not in its own topic list', () => {
    const odd: Feed = {
      generated: '2026-11-13T11:50:00+00:00',
      items: [item('w1', { topic: 'world', cluster: 'cw' }), item('u1'), item('u2', { subtopic: 'politics', published: '2026-11-13T09:00:00+00:00' })],
      clusters: [{ id: 'cw', title: 'w', topic: 'us', lead: 'w1', published: '', sources: 1, items: ['w1'] }],  // a US cluster whose only member is a World item
    };
    expect(storyPage(odd, 'cw')?.related.map((s) => s.item.id)).toEqual(['u1', 'u2']);
  });
});

describe('coverageHeading', () => {
  it('counts distinct sources and says so when one outlet has several articles', () => {
    expect(coverageHeading(2, 2)).toBe('Coverage from 2 sources');
    expect(coverageHeading(1, 1)).toBe('Coverage from 1 source');
    expect(coverageHeading(2, 3)).toBe('3 articles from 2 sources');  // two rows from one outlet
    expect(coverageHeading(1, 2)).toBe('2 articles from 1 source');
    const page = storyPage(feed, 'c1');  // the fixture's c1: 3 articles from 2 distinct sources
    expect(coverageHeading(page?.sources ?? 0, page?.items.length ?? 0)).toBe('3 articles from 2 sources');
  });
});

describe('pictures and sections', () => {
  const NAME = 'a1b2c3d4e5f60718.jpg';
  it('serves a picture only from our own site and only for names the ingest writes', () => {
    expect(imageSrc(item('x', { img: NAME }))).toBe(`/data/img/${NAME}`);
    for (const bad of ['../x.jpg', 'https://evil.example/a.jpg', 'A1B2C3D4E5F60718.jpg', 'a1b2c3d4e5f60718.svg', '']) {
      expect(imageSrc(item('x', { img: bad }))).toBeUndefined();
    }
    expect(imageSrc(item('x'))).toBeUndefined();
    expect(imageSrc(item('x', { img: 5 as unknown as string }))).toBeUndefined();
  });

  const story = (id: string, topic: Item['topic'], over: Partial<Item> = {}) => ({ item: item(id, { topic, ...over }), cluster: undefined, sources: 1 });
  it('groups by topic in a fixed order; the lead prefers a story with a picture; the top story is left out', () => {
    const list = [
      story('w1', 'world'), story('u1', 'us'), story('u2', 'us', { img: NAME }), story('u3', 'us'), story('u4', 'us'),
      story('top', 'tech'), story('t1', 'tech'),
    ];
    const out = sections(list, list[5]);
    expect(out.map((s) => s.topic)).toEqual(['us', 'world', 'tech']);
    const us = out[0];
    expect(us?.lead.item.id).toBe('u2');  // the one with a picture
    expect(us?.more.map((s) => s.item.id)).toEqual(['u1', 'u3']);  // then the newest others, two at most
    expect(us?.total).toBe(4);
    expect(out[2]?.lead.item.id).toBe('t1');
  });
  it('puts US Politics and Chicago right after US, and the US section leaves out the politics stories', () => {
    const list = [
      story('u1', 'us'), story('p1', 'us', { subtopic: 'politics' }), story('p2', 'us', { subtopic: 'politics' }),
      story('c1', 'chicago', { subtopic: 'chicago' }), story('w1', 'world'),
    ];
    const out = sections(list, undefined);
    expect(out.map((s) => s.key)).toEqual(['us', 'us-politics', 'chicago', 'world']);
    expect(out.map((s) => s.label)).toEqual(['US', 'US Politics', 'Chicago', 'World']);
    expect(out[0]?.total).toBe(1);  // u1 only: the politics stories are in their own section
    expect(out[1]).toMatchObject({ total: 2, view: 'politics', topic: 'us' });
    expect(out[2]).toMatchObject({ total: 1, route: '#/discovery/chicago' });
    expect(out[0]?.route).toBeUndefined();  // a topic with a tab has no route
  });
  describe('choosing the For You sections', () => {
    const list = [
      story('u1', 'us'), story('p1', 'us', { subtopic: 'politics' }), story('c1', 'chicago', { subtopic: 'chicago' }),
      story('w1', 'world'), story('t1', 'tech'),
    ];
    const keys = (hidden: string[] = [], order: string[] = []) => sections(list, undefined, hidden, order).map((s) => s.key);

    it('shows every section in the default order when nothing is chosen', () => {
      expect(keys()).toEqual(['us', 'us-politics', 'chicago', 'world', 'tech']);
      expect(orderedKeys()).toEqual(SECTION_KEYS);
      expect(orderedKeys([])).toEqual(SECTION_KEYS);
    });
    it('drops a hidden section from For You only', () => {
      expect(keys(['chicago', 'world'])).toEqual(['us', 'us-politics', 'tech']);
      expect(keys(SECTION_KEYS)).toEqual([]);
    });
    it('follows the chosen order', () => {
      expect(keys([], ['tech', 'world', 'chicago', 'us-politics', 'us'])).toEqual(['tech', 'world', 'chicago', 'us-politics', 'us']);
    });
    it('ignores unknown keys and puts a section the order does not mention after its default predecessor', () => {
      expect(orderedKeys(['nope', 'world', 'us', 'world'])).toEqual(['world', 'india', 'tech', 'business', 'us', 'us-politics', 'chicago']);
      expect(orderedKeys(['business', 'us'])).toEqual(['business', 'us', 'us-politics', 'chicago', 'world', 'india', 'tech']);
    });
    it('puts the politics stories back into US when US Politics is hidden, and leaves them out when it is shown', () => {
      const us = (hidden: string[]) => sections(list, undefined, hidden).find((s) => s.key === 'us');
      expect(us([])?.total).toBe(1);  // u1 only
      expect(us(['us-politics'])?.total).toBe(2);  // u1 and p1: not lost
      expect(sections(list, undefined, ['us-politics']).map((s) => s.key)).not.toContain('us-politics');
    });
    it('moves a key one place and stops at the ends', () => {
      expect(movedKey(['a', 'b', 'c'], 'b', -1)).toEqual(['b', 'a', 'c']);
      expect(movedKey(['a', 'b', 'c'], 'b', 1)).toEqual(['a', 'c', 'b']);
      expect(movedKey(['a', 'b', 'c'], 'a', -1)).toEqual(['a', 'b', 'c']);
      expect(movedKey(['a', 'b', 'c'], 'c', 1)).toEqual(['a', 'b', 'c']);
      expect(movedKey(['a', 'b'], 'zz', 1)).toEqual(['a', 'b']);
    });
    it('labels a section by its own label, else its topic', () => {
      const label = (key: string) => sectionLabel(SECTION_TOPICS.find((d) => d.key === key) as (typeof SECTION_TOPICS)[number]);
      expect(label('us-politics')).toBe('US Politics');
      expect(label('tech')).toBe('Technology');
    });
  });
  it('shows no politics or Chicago section when there are none', () => {
    expect(sections([story('u1', 'us')], undefined).map((s) => s.key)).toEqual(['us']);
  });
  it('lists Chicago stories in For You and in the Chicago tile, never in the US tab', () => {
    const feed = { generated: '', items: [item('c1', { topic: 'chicago', subtopic: 'chicago' }), item('u1', { topic: 'us' })], clusters: [] } as unknown as Feed;
    expect(stories(feed, 'all').map((s) => s.item.id).sort()).toEqual(['c1', 'u1']);
    expect(stories(feed, 'us').map((s) => s.item.id)).toEqual(['u1']);
    expect(stories(feed, 'chicago').map((s) => s.item.id)).toEqual(['c1']);
    expect(subtopicLabel('politics')).toBe('US Politics');
    expect(topicLabel('chicago')).toBe('Chicago');
  });
  it('keeps only well-formed source statuses, and an id like __proto__ cannot change the prototype', () => {
    const base = { generated: '', items: [], clusters: [] };
    const sources = JSON.parse('{"npr":{"name":"NPR","ok":true,"items":3,"filtered":2,"duplicates":1},"bad":{"ok":"yes","items":1},"__proto__":{"ok":true,"items":1},"x":null}') as unknown;
    const out = parseFeed({ ...base, sources })?.sources;
    expect(out?.npr).toEqual({ name: 'NPR', ok: true, items: 3, filtered: 2, duplicates: 1 });
    expect(out && 'bad' in out).toBe(false);
    expect(out && 'x' in out).toBe(false);
    expect(Object.getPrototypeOf(out)).toBe(Object.prototype);
    expect(parseFeed({ ...base, sources: [1] })?.sources).toBeUndefined();
    expect(parseFeed(base)?.sources).toBeUndefined();
  });
  it('leaves out a topic with nothing and the whole cluster of the top story', () => {
    const c = { id: 'c', title: '', topic: 'us' as const, lead: 'a', published: '', sources: 2, items: [] };
    const a = { item: item('a'), cluster: c, sources: 2 };
    const b = { item: item('b'), cluster: c, sources: 2 };
    expect(sections([a, b], a)).toEqual([]);
    expect(sections([], undefined)).toEqual([]);
  });
});

describe('splitRecent', () => {
  const now = new Date('2026-11-15T12:00:00Z');
  const story = (id: string, published: string) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published, source: 's', topic: 'local' as const }, cluster: undefined, sources: 1 });
  it('puts the last 24 hours first and everything else, including bad dates, under earlier', () => {
    const list = [story('a', '2026-11-15T10:00:00Z'), story('b', '2026-11-14T13:00:00Z'), story('c', '2026-11-14T11:00:00Z'), story('d', 'garbage')];
    const { recent, earlier } = splitRecent(list, now);
    expect(recent.map((s) => s.item.id)).toEqual(['a', 'b']);
    expect(earlier.map((s) => s.item.id)).toEqual(['c', 'd']);
    expect(splitRecent([story('bad', 'garbage'), story('old', '2026-11-01T00:00:00Z')], now).earlier.map((s) => s.item.id)).toEqual(['old', 'bad']);  // bad dates last
  });
});

describe('discovery', () => {
  const now = new Date('2026-11-15T12:00:00Z');
  const mk = (id: string, published: string, sources: number, subtopic?: string) => ({
    item: { id, title: id, url: 'https://x.test', summary: '', published, source: 's', topic: 'us' as const, subtopic },
    cluster: sources > 1 ? { id: `c-${id}`, title: id, topic: 'us' as const, lead: id, published, sources, items: [id] } : undefined,
    sources,
  });
  const list = [  // newest first
    mk('new1', '2026-11-15T11:50:00Z', 1, 'cricket'), mk('wide3', '2026-11-15T10:00:00Z', 3), mk('wide7', '2026-11-15T09:00:00Z', 7),
    mk('top', '2026-11-15T08:00:00Z', 12, 'cricket'), mk('nfl1', '2026-11-14T08:00:00Z', 1, 'nfl'), mk('old', '2026-11-10T08:00:00Z', 9, 'cricket'),
  ];
  it('ranks widely covered stories by sources, leaves out the top story, and keeps Just in to the last day', () => {
    const d = discovery(list, now);  // the top story is wide7: 'top' has more sources but has cooled for longer
    expect(d.widely.map((s) => s.item.id)).toEqual(['top', 'wide3']);
    expect(d.justIn.map((s) => s.item.id)).toEqual(['new1']);
    expect(discovery([mk('old', '2026-11-01T00:00:00Z', 1)], now).justIn).toEqual([]);
  });
  it('leaves out everything For You shows when told what that is', () => {
    const onForYou = seenStories();
    onForYou.add(list[2] as Story);  // wide7
    onForYou.add(list[0] as Story);  // new1
    const d = discovery(list, now, [], onForYou);
    expect(d.widely.map((s) => s.item.id)).toEqual(['top', 'wide3']);
    expect(d.justIn).toEqual([]);
  });
  it('lets one source have at most two stories in Just in', () => {
    const burst = [1, 2, 3, 4].map((n) => mk(`b${n}`, `2026-11-15T11:0${n}:00Z`, 1));
    const other = { ...mk('o1', '2026-11-15T10:00:00Z', 1), item: { ...mk('o1', '2026-11-15T10:00:00Z', 1).item, source: 'other' } };
    expect(discovery([...burst, other], now).justIn.map((s) => s.item.id)).toEqual(['b1', 'b2', 'o1']);
  });
  it('counts every story of a sub-topic, top story included, so a tile matches the list it opens', () => {
    expect(discovery(list, now).corners).toEqual([]);  // cricket and NFL have the Sports tab: they are not among the four fixed tiles
    expect(discovery([], now)).toEqual({ widely: [], justIn: [], corners: [] });
  });
  it('titles sub-topics', () => {
    expect([subtopicLabel('cricket'), subtopicLabel('nfl'), subtopicLabel('f1'), subtopicLabel('soccer')]).toEqual(['Cricket', 'NFL', 'F1', 'Soccer']);
  });
});

describe('tab-only topics stay out of For You', () => {
  const item = (id: string, topic: 'us' | 'local' | 'sports', cluster?: string) => ({ id, title: id, url: 'https://x.test', summary: '', published: '2026-11-15T10:00:00Z', source: 's', topic, cluster });
  const feed = {
    generated: '2026-11-15T11:30:00Z',
    items: [item('a', 'us'), item('sp1', 'sports'), item('l1', 'local'), item('l2', 'local', 'c1'), item('l3', 'local', 'c1')],
    clusters: [{ id: 'c1', title: 'Local cluster', topic: 'local' as const, lead: 'l2', published: '2026-11-15T10:00:00Z', sources: 2, items: ['l2', 'l3'] }],
  };
  it('leaves local out of "all" but still returns it for the local topic', () => {
    expect(stories(feed, 'all').map((s) => s.item.id)).toEqual(['a']);
    expect(stories(feed, 'local').map((s) => s.item.id).sort()).toEqual(['l1', 'l2']);
    expect(stories(feed, 'sports').map((s) => s.item.id)).toEqual(['sp1']);
  });
  it('keeps a local cluster out of For You even when a non-local story joined it', () => {
    const mixed = { ...feed, items: [...feed.items, item('u', 'us', 'c1')] };
    expect(stories(mixed, 'all').map((s) => s.item.id)).toEqual(['a']);
  });
  it('has no Local or Sports topic chip or section, and still labels their stories', () => {
    expect(TOPICS.map((t) => t.id)).not.toContain('local');
    expect(TOPICS.map((t) => t.id)).not.toContain('sports');
    expect(topicLabel('sports')).toBe('Sports');
    expect(topicLabel('local')).toBe('Local');
    expect(sections(stories(feed, 'all'), undefined).map((s) => s.topic)).not.toContain('local');
  });
});

describe('sports tab helpers', () => {
  const mk = (id: string, subtopic?: string) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published: '2026-11-15T10:00:00Z', source: 's', topic: 'sports' as const, subtopic }, cluster: undefined, sources: 1 });
  it('orders sub-topics by story count and ignores untagged stories', () => {
    expect(subtopicsOf([mk('a', 'nfl'), mk('b', 'soccer'), mk('c', 'soccer'), mk('d')])).toEqual(['soccer', 'nfl']);
    expect(subtopicsOf([])).toEqual([]);
  });
  it('merges a sub-topic, keeps the newest as its lead, and shows only the two fixed tiles', () => {
    const now = new Date('2026-11-15T12:00:00Z');
    const us = (id: string, published: string) => ({ ...mk(id, 'politics'), item: { ...mk(id, 'politics').item, topic: 'us' as const, published } });
    const corners = discovery([us('a', '2026-11-15T09:00:00Z'), us('n', '2026-11-15T11:00:00Z'), mk('x', 'nfl'), mk('m', 'markets')], now).corners;
    expect(corners).toEqual([]);  // Politics has its own chip; NFL and Markets have tabs
    expect(subtopicRoute('sports', 'nfl')).toBe('#/sports/nfl');
    expect(subtopicRoute('business', 'markets')).toBe('#/discovery/markets');
  });
});

describe('sportSections', () => {
  it('always lists NFL, then cricket, then tennis, whatever the story counts', () => {
    const got = sportSections([mk('t1', 'tennis'), mk('t2', 'tennis'), mk('t3', 'tennis'), mk('c1', 'cricket'), mk('c2', 'cricket'), mk('n1', 'nfl')]);
    expect(got.map((g) => g.sub)).toEqual(['nfl', 'cricket', 'tennis']);
  });

  const mk = (id: string, subtopic?: string, img?: string) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published: '2026-11-15T10:00:00Z', source: 's', topic: 'sports' as const, subtopic, img }, cluster: undefined, sources: 1 });
  it('makes a section per sport, most stories first, led by a story with a picture', () => {
    const got = sportSections([mk('c1', 'cricket'), mk('n1', 'nfl'), mk('n2', 'nfl', '0123456789abcdef.jpg'), mk('n3', 'nfl'), mk('n4', 'nfl'), mk('x')]);
    expect(got.map((g) => [g.sub, g.label, g.lead.item.id, g.more.map((m) => m.item.id), g.total])).toEqual([
      ['nfl', 'NFL', 'n2', ['n1', 'n3'], 4],
      ['cricket', 'Cricket', 'c1', [], 1],
    ]);
  });
  it('gives an unknown sport a colour and no sections for no stories', () => {
    expect(sportSections([mk('a', 'curling')])[0]?.color).toMatch(/^#/);
    expect(sportSections([])).toEqual([]);
  });
});

describe('teamStories', () => {
  const mk = (id: string, title: string) => ({ item: { id, title, url: 'https://x.test', summary: '', published: '2026-11-15T10:00:00Z', source: 's', topic: 'sports' as const }, cluster: undefined, sources: 1 });
  it('keeps the stories whose headline names a followed team, in order', () => {
    const list = [mk('a', 'Bears rally late'), mk('b', 'Lions win'), mk('c', 'Why the bears hibernate')];
    expect(teamStories(list, (t) => /bears/i.test(t)).map((s) => s.item.id)).toEqual(['a', 'c']);
    expect(teamStories(list, null)).toEqual([]);
  });
});

describe('byBreaking', () => {
  const now = new Date('2026-11-16T12:00:00Z');
  const mk = (id: string, published: string, sources = 1) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published, source: 's', topic: 'sports' as const }, cluster: undefined, sources });
  const hoursAgo = (h: number) => new Date(now.getTime() - h * 3600_000).toISOString();
  const ids = (list: ReturnType<typeof mk>[]) => byBreaking(list, now).map((s) => s.item.id);

  it('keeps plain newest-first order when every story has one source', () => {
    expect(ids([mk('old', hoursAgo(5)), mk('new', hoursAgo(1)), mk('mid', hoursAgo(3))])).toEqual(['new', 'mid', 'old']);
  });

  it('lifts a widely covered story, a little less the older it is', () => {
    // covered3 (4h old, 2 extra sources) ranks about 0.7h ago and covered2 (2.5h old, 1 extra) about 0.7h ago: both above the 1h story
    expect(ids([mk('fresh', hoursAgo(1)), mk('covered3', hoursAgo(4), 3), mk('covered2', hoursAgo(2.5), 2)])).toEqual(['covered3', 'covered2', 'fresh']);
  });

  it('caps the lift at three extra sources and gives a day-old story none', () => {
    // huge (10h, 9 sources) ranks as 10h - 3.5h = 6.5h ago: behind the 3h story. The two over a day old have no lift.
    expect(ids([mk('huge', hoursAgo(10), 9), mk('new', hoursAgo(3)), mk('stale', hoursAgo(30), 4), mk('newer', hoursAgo(29))])).toEqual(['new', 'huge', 'newer', 'stale']);
  });

  it('fades smoothly: a story does not jump when it reaches a day old', () => {
    const before = ids([mk('wide', hoursAgo(23.9), 5), mk('b', hoursAgo(20))]);
    const after = ids([mk('wide', hoursAgo(24.1), 5), mk('b', hoursAgo(20))]);
    expect(before).toEqual(['b', 'wide']);
    expect(after).toEqual(before);  // no change across the 24 hour mark
  });

  it('treats a future date as just now and a bad source count as one source', () => {
    expect(ids([mk('now', hoursAgo(0.5)), mk('future', new Date(now.getTime() + 3600_000).toISOString())])).toEqual(['future', 'now']);
    const odd = [mk('nan', hoursAgo(2), Number.NaN), mk('inf', hoursAgo(3), Number.POSITIVE_INFINITY), mk('neg', hoursAgo(4), -3), mk('one', hoursAgo(1))];
    expect(ids(odd)).toEqual(['one', 'nan', 'inf', 'neg']);
  });

  it('sorts an unreadable date last, keeps input order on ties, and does not change the input', () => {
    const list = [mk('bad1', 'not a date', 3), mk('ok', hoursAgo(2)), mk('bad2', 'also bad')];
    const copy = [...list];
    expect(ids(list)).toEqual(['ok', 'bad1', 'bad2']);
    expect(list).toEqual(copy);
    expect(byBreaking([], now)).toEqual([]);
  });
});

describe('mixSources', () => {
  const mk = (id: string, source: string) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published: '2026-11-16T10:00:00Z', source, topic: 'sports' as const }, cluster: undefined, sources: 1 });
  const ids = (list: ReturnType<typeof mk>[]) => mixSources(list).map((s) => s.item.id);

  it('breaks a long run from one source with the next story of another', () => {
    const list = [mk('e1', 'ESPN'), mk('e2', 'ESPN'), mk('e3', 'ESPN'), mk('e4', 'ESPN'), mk('n1', 'NFL.com'), mk('n2', 'NFL.com')];
    expect(ids(list)).toEqual(['e1', 'e2', 'n1', 'e3', 'e4', 'n2']);
  });

  it('keeps each source in its own order and drops nothing', () => {
    const list = [mk('e1', 'ESPN'), mk('e2', 'ESPN'), mk('e3', 'ESPN'), mk('n1', 'NFL.com'), mk('n2', 'NFL.com'), mk('n3', 'NFL.com'), mk('e4', 'ESPN')];
    const got = ids(list);
    expect([...got].sort()).toEqual(['e1', 'e2', 'e3', 'e4', 'n1', 'n2', 'n3']);
    expect(got.filter((i) => i.startsWith('e'))).toEqual(['e1', 'e2', 'e3', 'e4']);
    expect(got.filter((i) => i.startsWith('n'))).toEqual(['n1', 'n2', 'n3']);
    expect(got).toEqual(['e1', 'e2', 'n1', 'e3', 'n2', 'n3', 'e4']);
  });

  it('leaves the order alone when sources already alternate, when there is one source, and for an empty list', () => {
    const alternating = [mk('e1', 'ESPN'), mk('n1', 'NFL.com'), mk('e2', 'ESPN'), mk('n2', 'NFL.com')];
    expect(ids(alternating)).toEqual(['e1', 'n1', 'e2', 'n2']);
    const one = [mk('a', 'ESPN'), mk('b', 'ESPN'), mk('c', 'ESPN'), mk('d', 'ESPN')];
    expect(ids(one)).toEqual(['a', 'b', 'c', 'd']);
    expect(mixSources([])).toEqual([]);
  });

  it('only reaches for another source within the look-ahead', () => {
    const far = [...Array.from({ length: 10 }, (_, i) => mk('e' + i, 'ESPN')), mk('n1', 'NFL.com')];
    // n1 is 11th: it is out of reach until the ESPN run has been taken down far enough, then it is pulled in
    expect(ids(far)).toEqual(['e0', 'e1', 'e2', 'n1', 'e3', 'e4', 'e5', 'e6', 'e7', 'e8', 'e9']);
    const veryFar = [...Array.from({ length: 30 }, (_, i) => mk('e' + i, 'ESPN')), mk('n1', 'NFL.com')];
    expect(ids(veryFar).indexOf('n1')).toBe(23);  // 30 + 1 stories: pulled in once it is within 8 places
  });

  it('never moves a widely covered story or counts it towards a run', () => {
    const wide = { ...mk('w', 'ESPN'), sources: 3 };
    const list = [mk('e1', 'ESPN'), mk('e2', 'ESPN'), wide, mk('e3', 'ESPN'), mk('n1', 'NFL.com')];
    expect(ids(list)).toEqual(['e1', 'e2', 'w', 'e3', 'n1']);  // w stays third; the run restarts after it
    const lead = [wide, mk('e1', 'ESPN'), mk('e2', 'ESPN'), mk('e3', 'ESPN'), mk('n1', 'NFL.com')];
    expect(ids(lead)).toEqual(['w', 'e1', 'e2', 'n1', 'e3']);
  });

  it('does not change the input', () => {
    const list = [mk('e1', 'ESPN'), mk('e2', 'ESPN'), mk('e3', 'ESPN'), mk('n1', 'NFL.com')];
    const copy = [...list];
    mixSources(list);
    expect(list).toEqual(copy);
  });
});

describe('World News corner', () => {
  const now = new Date('2026-11-16T12:00:00Z');
  const mk = (id: string, topic: string, subtopic?: string, published = '2026-11-16T10:00:00Z') => ({ item: { id, title: id, url: 'https://x.test', summary: '', published, source: 's', topic: topic as 'world', subtopic }, cluster: undefined, sources: 1 });

  it('treats an untagged world story as the world sub-topic, and leaves a tagged or other story alone', () => {
    expect(subtopicOf(mk('a', 'world').item)).toBe('world');
    expect(subtopicOf(mk('b', 'tech', 'linux').item)).toBe('linux');
    expect(subtopicOf(mk('c', 'us').item)).toBeUndefined();
    expect(subtopicLabel('world')).toBe('World News');
  });

  it('makes no Browse tile for film sub-topics, whatever their topic', () => {
    const list = [mk('i1', 'india', 'bollywood'), mk('i2', 'india', 'south'), mk('n1', 'sports', 'nfl')];
    expect(discovery(list, now).corners).toEqual([]);  // no film tiles, and NFL is not one of the four
  });

  it('labels the Linux and entertainment tiles', () => {
    expect(['linux', 'science', 'bollywood', 'south', 'hollywood'].map(subtopicLabel)).toEqual(['Linux', 'Science and Space', 'Bollywood', 'South Cinema', 'Hollywood']);
    expect(topicLabel('entertainment')).toBe('Entertainment');
  });

  it('keeps entertainment out of For you and out of Browse, and routes it to the Films tab', () => {
    const feed: Feed = { generated: '2026-11-16T11:00:00Z', items: [mk('u1', 'us').item, mk('e1', 'entertainment', 'hollywood').item, mk('e2', 'entertainment', 'south').item, mk('n1', 'sports', 'nfl').item], clusters: [] };
    expect(stories(feed, 'all').map((s) => s.item.id)).toEqual(['u1']);
    expect(discovery(stories(feed, 'all'), now).corners).toEqual([]);  // the Films tab has them, Browse has no film tiles
    const sci: Feed = { generated: '2026-11-16T11:00:00Z', items: [mk('u1', 'us').item, mk('s1', 'science', 'science').item], clusters: [] };
    expect(stories(sci, 'all').map((s) => s.item.id)).toEqual(['u1']);  // Science is Browse-only
    expect(discovery(stories(sci, 'all'), now, stories(sci, 'science')).corners.map((c) => [c.id, c.total, subtopicRoute(c.topic, c.id)])).toEqual([['science', 1, '#/discovery/science']]);
    expect(subtopicRoute('entertainment', 'south')).toBe('#/films/south');
    expect(parseRoute('#/films')).toEqual({ kind: 'films' });
    expect(parseRoute('#/films/south')).toEqual({ kind: 'films', sub: 'south' });
    expect(parseRoute('#/films/S!')).toEqual({ kind: 'home' });
  });

  it('has no World News tile (the World chip has the list), but its old link still resolves', () => {
    const list = [mk('w1', 'world', undefined, '2026-11-16T09:00:00Z'), mk('g1', 'tech', 'linux', '2026-11-16T08:00:00Z'), mk('u1', 'us')];
    const corners = discovery(list, now).corners;
    expect(corners.some((c) => c.id === 'world')).toBe(false);
    expect(corners.some((c) => c.id === 'linux')).toBe(true);
    expect(subtopicRoute('world', 'world')).toBe('#/discovery/world');
  });
});

describe('the fixed corners', () => {
  const now = new Date('2026-11-16T12:00:00Z');
  it('send an old Gadgets link to Browse', () => {
    expect(parseRoute('#/discovery/gadgets')).toEqual({ kind: 'discovery' });
  });
  const sub = (id: string, topic: 'world' | 'tech' | 'science' | 'us' | 'sports' | 'business', subtopic: string | undefined, published: string) =>
    ({ item: { id, title: id, url: 'https://x.test', summary: '', published, source: 's', topic, ...(subtopic ? { subtopic } : {}) }, cluster: undefined, sources: 1 });
  it('are Linux then Science and Space, whatever was published last', () => {
    const list = [
      sub('p', 'us', 'politics', '2026-11-16T11:59:00Z'), sub('s', 'science', 'science', '2026-11-16T11:00:00Z'),
      sub('g', 'tech', 'linux', '2026-11-16T10:00:00Z'), sub('w', 'world', undefined, '2026-11-16T09:00:00Z'),
      sub('n', 'sports', 'nfl', '2026-11-16T11:58:00Z'), sub('b', 'business', 'markets', '2026-11-16T11:57:00Z'),
    ];
    const corners = discovery(list, now).corners;
    expect(corners.map((c) => c.label)).toEqual(['Linux', 'Science and Space']);
    expect(corners.map((c) => subtopicRoute(c.topic, c.id))).toEqual([...CORNER_ROUTES]);
  });
  it('send the old Health and Opinion links to Browse', () => {
    for (const id of ['health', 'opinion']) expect(parseRoute(`#/discovery/${id}`)).toEqual({ kind: 'discovery' });
  });
  it('leave out a tile that has no stories', () => {
    expect(discovery([sub('g', 'tech', 'linux', '2026-11-16T11:00:00Z')], now).corners.map((c) => c.id)).toEqual(['linux']);
  });
});

describe('one tile per list', () => {
  const now = new Date('2026-11-16T12:00:00Z');
  const mk = (id: string, topic: string, published: string) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published, source: 's', topic: topic as 'world', subtopic: 'science' }, cluster: undefined, sources: 1 });
  it('joins a science copy of a World or Business story to the one Science tile', () => {
    const list = [mk('a', 'science', '2026-11-16T10:00:00Z'), mk('b', 'world', '2026-11-16T11:00:00Z'), mk('c', 'business', '2026-11-16T09:00:00Z')];
    const corners = discovery(list, now).corners;
    expect(corners).toHaveLength(1);
    expect(corners[0]).toMatchObject({ id: 'science', total: 3 });
    expect(corners[0]?.lead.item.id).toBe('b');
    expect(corners[0]?.topic).toBe('world');  // follows the lead
  });
  it('does not make a Sports tile from a sub-topic id that is also a Browse tile', () => {
    const corners = discovery([mk('w', 'world', '2026-11-16T10:00:00Z'), mk('s', 'sports', '2026-11-16T09:00:00Z')], now).corners;
    expect(corners.map((c) => subtopicRoute(c.topic, c.id))).toEqual(['#/discovery/science']);  // the Sports copy is not a tile: Sports has its own tab
  });
});

describe('Films order', () => {
  it('puts South Cinema first, then Bollywood, then Hollywood, and any other sub-topic last', () => {
    expect(inOrder(['hollywood', 'bollywood', 'south'], FILM_ORDER)).toEqual(['south', 'bollywood', 'hollywood']);
    expect(inOrder(['x', 'hollywood', 'south'], FILM_ORDER)).toEqual(['south', 'hollywood', 'x']);
    expect(inOrder([], FILM_ORDER)).toEqual([]);
  });
});

describe('briefing', () => {
  const now = new Date('2026-11-17T12:00:00+00:00');
  const at = (id: string, topic: Item['topic'], sources: number, hoursAgo = 2): Story => ({
    item: item(id, { topic, published: new Date(now.getTime() - hoursAgo * 3_600_000).toISOString() }),
    cluster: undefined,
    sources,
  });
  it('takes the best of each topic first, then the best of the rest', () => {
    const list = [at('u1', 'us', 9), at('u2', 'us', 8), at('u3', 'us', 7), at('w', 'world', 2), at('b', 'business', 1)];
    expect(briefing(list, now, 3).map((s) => s.item.id)).toEqual(['u1', 'w', 'b']);
    expect(briefing(list, now, 5).map((s) => s.item.id)).toEqual(['u1', 'u2', 'u3', 'w', 'b']);
  });
  it('skips stories older than a day and handles a short list', () => {
    expect(briefing([at('old', 'us', 9, 30), at('new', 'us', 1)], now).map((s) => s.item.id)).toEqual(['new']);
    expect(briefing([], now)).toEqual([]);
  });
});

describe('story outlets', () => {
  it('lists the distinct sources of a clustered story, the lead first', () => {
    const feed: Feed = {
      generated: '2026-11-17T12:00:00+00:00',
      items: [
        item('a', { source: 'NPR', cluster: 'k', topic: 'us' }),
        item('b', { source: 'BBC', cluster: 'k', topic: 'us' }),
        item('c', { source: 'BBC', cluster: 'k', topic: 'us' }),
      ],
      clusters: [{ id: 'k', title: 't', topic: 'us', lead: 'b', published: '', sources: 2, items: ['a', 'b', 'c'] }],
    };
    expect(stories(feed, 'us')[0]?.outlets).toEqual(['BBC', 'NPR']);
  });

  it('lists only the members present in the tab, while the count stays cluster-wide', () => {
    const feed: Feed = {
      generated: '2026-11-17T12:00:00+00:00',
      items: [
        item('a', { source: 'NPR', cluster: 'k', topic: 'us' }),
        item('b', { source: 'BBC', cluster: 'k', topic: 'world' }),
      ],
      clusters: [{ id: 'k', title: 't', topic: 'us', lead: 'a', published: '', sources: 5, items: ['a', 'b', 'x', 'y', 'z'] }],
    };
    const story = stories(feed, 'us')[0];
    expect(story?.sources).toBe(5);
    expect(story?.outlets).toEqual(['NPR']);
  });
});

describe('For you shows each story once', () => {
  const at = '2026-12-07T12:00:00+00:00';
  const story = (id: string, topic: Story['item']['topic'], source: string, title: string): Story => (
    { item: { id, topic, source, title, url: `https://example.com/${id}`, published: at, summary: '' }, cluster: undefined, sources: 1 }
  );
  const top = story('top', 'business', 'A', 'SpaceX and Tesla terminate merger talks after valuation clash');

  it('leaves out a retelling of the top story or of an earlier story, whatever its topic', () => {
    const list = [
      story('again', 'us', 'B', 'Tesla, SpaceX call off merger discussions, regulatory filing says'),
      story('cta', 'us', 'B', 'CTA Purple Line trains suspended through Evanston due to emergency track work'),
      story('cta2', 'us', 'C', 'CTA Purple Line suspended between Howard and Linden Monday morning'),
      story('other', 'tech', 'D', 'Musk says SpaceX shares could reach Trump Accounts within a week'),
    ];
    expect(sections(list, top).flatMap((g) => [g.lead, ...g.more]).map((s) => s.item.id)).toEqual(['cta', 'other']);
  });

  it('does not repeat a briefing story in the sections', () => {
    const list = [story('one', 'us', 'A', 'Senator will not seek another term')];
    const seen = seenStories();
    expect(briefing(list, new Date(at), 5, seen)).toHaveLength(1);
    expect(sections(list, undefined, [], [], seen)).toEqual([]);
  });

  it('prefers outlets the section does not have yet', () => {
    const list = [
      story('a1', 'india', 'A', 'Alpha budget passes'),
      story('a2', 'india', 'A', 'Bravo dam opens'),
      story('a3', 'india', 'A', 'Charlie court rules'),
      story('b1', 'india', 'B', 'Delta rail strike'),
      story('c1', 'india', 'C', 'Echo monsoon forecast'),
    ];
    const [g] = sections(list, undefined);
    expect([g?.lead, ...(g?.more ?? [])].map((s) => s?.item.id)).toEqual(['a1', 'b1', 'c1']);
    expect(g?.total).toBe(5);
  });

  it('remembers every outlet headline of a clustered story', () => {
    const cluster = { id: 'k', lead: 'top', items: ['top', 'm'], sources: 2, title: top.item.title, topic: 'business' as const, published: at };
    const member = { ...story('m', 'business', 'E', 'Musk ends effort to combine carmaker with rocket firm').item, cluster: 'k' };
    const seen = seenStories({ generated: at, items: [member], clusters: [cluster] });
    seen.add({ ...top, cluster });
    expect(seen.has(story('x', 'us', 'F', 'Why Musk will not combine his carmaker and rocket company'))).toBe(true);
  });

  it('keeps unrelated stories that share only a stock phrase', () => {
    const seen = seenStories();
    seen.add(story('t', 'us', 'A', 'Supreme Court rules on Texas voting map'));
    expect(seen.has(story('o', 'us', 'B', 'Supreme Court rules for Ohio nurse in overtime case'))).toBe(false);
  });

  it('checks every outlet headline of a clustered candidate', () => {
    const cluster = { id: 'k', lead: 'c', items: ['c', 'm'], sources: 2, title: 'x', topic: 'us' as const, published: at };
    const member = { ...story('m', 'us', 'E', 'CTA Purple Line suspended in Evanston').item, cluster: 'k' };
    const seen = seenStories({ generated: at, items: [member], clusters: [cluster] });
    seen.add(story('a', 'us', 'A', 'CTA Purple Line trains suspended through Evanston'));
    expect(seen.has({ ...story('c', 'us', 'B', 'Commuters scramble this morning'), cluster })).toBe(true);
  });

  it('lists the stories after the lead newest first', () => {
    const when = (s: Story, hour: string): Story => ({ ...s, item: { ...s.item, published: `2026-12-07T${hour}:00:00+00:00` } });
    const list = [
      when(story('a1', 'india', 'A', 'Alpha budget passes'), '12'),
      when(story('a2', 'india', 'A', 'Bravo dam opens'), '11'),
      when(story('b1', 'india', 'B', 'Delta rail strike'), '09'),
    ];
    expect(sections(list, undefined)[0]?.more.map((s) => s.item.id)).toEqual(['a2', 'b1']);
  });
});

describe('outletsLine', () => {
  it('shows at most two names and counts the rest from the total', () => {
    expect(outletsLine(['A', 'B', 'C'], 5)).toEqual({ names: ['A', 'B'], more: 3 });
  });
  it('has no +N when every outlet is shown', () => {
    expect(outletsLine(['A', 'B'], 2)).toEqual({ names: ['A', 'B'], more: 0 });
    expect(outletsLine(['A'], 1).more).toBe(0);
  });
  it('never goes negative when total is below the names held', () => {
    expect(outletsLine(['A', 'B'], 1).more).toBe(0);
  });
});

describe('leadOf', () => {
  const mk = (id: string, sources: number, img?: string) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published: '2026-11-16T10:00:00Z', source: id, topic: 'tech' as const, img }, cluster: undefined, sources });
  const pic = 'a1b2c3d4e5f60789.jpg';
  it('takes the newest story with a picture', () => {
    expect(leadOf([mk('a', 1), mk('b', 1, pic), mk('c', 1, pic)])?.item.id).toBe('b');
  });
  it('prefers the picture story more outlets cover, the newest of equals', () => {
    expect(leadOf([mk('a', 1, pic), mk('b', 3, pic), mk('c', 3, pic)])?.item.id).toBe('b');
  });
  it('ignores stories past the newest ten', () => {
    const list = [...Array.from({ length: 10 }, (_, i) => mk(`n${i}`, 1)), mk('late', 5, pic)];
    expect(leadOf(list)).toBeUndefined();
  });
  it('is undefined for an empty list or one with no pictures', () => {
    expect(leadOf([])).toBeUndefined();
    expect(leadOf([mk('a', 4)])).toBeUndefined();
  });
  const flat = (id: string, sources: number) => ({ ...mk(id, sources, pic), item: { ...mk(id, sources, pic).item, imgFlat: true } });
  it('skips a flat picture (a logo or screenshot on white), even one more outlets cover, and falls back to the next', () => {
    expect(leadOf([flat('a', 5), mk('b', 1, pic)])?.item.id).toBe('b');
    expect(leadOf([flat('a', 5), mk('b', 1)])).toBeUndefined();  // no other picture: the list has no big card, the story stays in it
  });
});

describe('leadPicture', () => {
  const base: Item = { id: 'a', title: 'a', url: 'https://x.test', summary: '', published: '2026-11-16T10:00:00Z', source: 's', topic: 'tech', img: 'a1b2c3d4e5f60789.jpg' };
  it('needs a picture that is not marked flat', () => {
    expect(leadPicture(base)).toBe(true);
    expect(leadPicture({ ...base, imgFlat: false })).toBe(true);
    expect(leadPicture({ ...base, imgFlat: true })).toBe(false);
    expect(leadPicture({ ...base, img: undefined })).toBe(false);
    expect(leadPicture({ ...base, img: '../x.jpg' })).toBe(false);
  });
  it('treats anything but a real true as not flat, so an old or odd feed still works', () => {
    expect(leadPicture({ ...base, imgFlat: 'yes' as unknown as boolean })).toBe(true);
    expect(leadPicture({ ...base, imgFlat: 1 as unknown as boolean })).toBe(true);
  });
  it('survives parseFeed untouched', () => {
    const feed = parseFeed({ generated: '2026-11-16T10:00:00Z', clusters: [], items: [{ ...base, imgFlat: true }, base] });
    expect(feed?.items.map((i) => i.imgFlat)).toEqual([true, undefined]);
  });
});

describe('a section lead', () => {
  const mk = (id: string, img?: string, imgFlat?: boolean) => ({ item: { id, title: id, url: 'https://x.test', summary: '', published: '2026-11-15T10:00:00Z', source: 's', topic: 'sports' as const, subtopic: 'nfl', img, imgFlat }, cluster: undefined, sources: 1 });
  it('is not a story whose only picture is flat', () => {
    const got = sportSections([mk('flat', '0123456789abcdef.jpg', true), mk('photo', 'fedcba9876543210.jpg')]);
    expect(got[0]?.lead.item.id).toBe('photo');
  });
});

describe('timeBuckets', () => {
  const at = (id: string, minsAgo: number) => ({ item: item(id, { published: new Date(NOW.getTime() - minsAgo * 60_000).toISOString() }), cluster: undefined, sources: 1 });
  it('is empty for an empty list', () => {
    expect(timeBuckets([], NOW)).toEqual([]);
  });
  it('cuts at one hour and one day, the boundary going to the older bucket', () => {
    const out = timeBuckets([at('a', 0), at('b', 59), at('c', 60), at('d', 1439), at('e', 1440), at('f', 5000)], NOW);
    expect(out.map((b) => [b.label, b.items.map((s) => s.item.id)])).toEqual([['Last hour', ['a', 'b']], ['Past day', ['c', 'd']], ['Earlier', ['e', 'f']]]);
  });
  it('leaves out empty buckets and keeps the order', () => {
    const out = timeBuckets([at('a', 5), at('b', 3000), at('c', 4000)], NOW);
    expect(out.map((b) => b.label)).toEqual(['Last hour', 'Earlier']);
    expect(out[1]?.items.map((s) => s.item.id)).toEqual(['b', 'c']);
  });
  it('counts a future-dated story as the last hour', () => {
    expect(timeBuckets([at('a', -30)], NOW)[0]?.label).toBe('Last hour');
  });
});


describe('Politics view', () => {
  const it1 = (id: string, topic: Item['topic'], subtopic?: string): Item => ({ id, title: id, url: 'https://x.test/' + id, summary: '', published: '2026-11-16T10:00:00Z', source: 's', topic, ...(subtopic ? { subtopic } : {}) });
  it('is a chip after US and lists only the US stories tagged politics', () => {
    const ids = TOPICS.map((t) => t.id);
    expect(ids[ids.indexOf('us') + 1]).toBe('politics');
    expect(topicLabel('politics')).toBe('Politics');
    const feed = { generated: '2026-11-16T11:00:00Z', items: [it1('a', 'us', 'politics'), it1('b', 'us'), it1('c', 'world', 'politics')], clusters: [], sources: {} } as unknown as Feed;
    expect(stories(feed, 'politics').map((s) => s.item.id)).toEqual(['a']);
  });
  it('splits US between the US and Politics chips, so no story is in both', () => {
    const feed = { generated: '2026-11-16T11:00:00Z', items: [it1('a', 'us', 'politics'), it1('b', 'us'), it1('c', 'us', 'politics'), it1('d', 'us')], clusters: [], sources: {} } as unknown as Feed;
    const us = stories(feed, 'us').map((s) => s.item.id).sort();
    const politics = stories(feed, 'politics').map((s) => s.item.id).sort();
    expect(us).toEqual(['b', 'd']);
    expect(politics).toEqual(['a', 'c']);
    expect(stories(feed, 'all').map((s) => s.item.id).sort()).toEqual(['a', 'b', 'c', 'd']);  // For you still sees every US story
  });
});

describe('Technology without Linux or AI', () => {
  const t = (id: string, title: string, subtopic?: string): Item => ({ id, title, url: 'https://x.test/' + id, summary: '', published: '2026-11-16T10:00:00Z', source: 's' + id, topic: 'tech', ...(subtopic ? { subtopic } : {}) });
  const feed = { generated: '2026-11-16T11:00:00Z', items: [t('a', 'Chip maker raises $2B'), t('g', 'Best TV deals this week', 'linux'), t('h', 'OpenAI ships a new model'), t('i', 'Phone gets an AI camera mode', 'linux')], clusters: [], sources: {} } as unknown as Feed;
  it('keeps Linux-tagged stories out of the Technology chip but not out of For you or the AI view', () => {
    expect(stories(feed, 'tech').map((s) => s.item.id)).toEqual(['a']);  // not Linux, not AI
    expect(stories(feed, 'all').map((s) => s.item.id).sort()).toEqual(['a', 'g', 'h', 'i']);  // Browse's Linux tile reads from here
    expect(stories(feed, 'ai').map((s) => s.item.id).sort()).toEqual(['h', 'i']);  // an AI story is an AI story, Linux or not
  });
  it('leaves Linux and AI stories out of the For you Technology section', () => {
    const out = sections(stories(feed, 'all'), undefined);
    const tech = out.find((x) => x.key === 'tech');
    expect(tech?.total).toBe(1);
    expect([tech?.lead, ...(tech?.more ?? [])].map((x) => x?.item.id)).toEqual(['a']);
  });
});

describe('AI view', () => {
  const item = (id: string, title: string, topic: Item['topic'] = 'tech'): Item => ({ id, title, url: 'https://x.test/' + id, summary: '', published: '2026-11-16T10:00:00Z', source: 's', topic });

  it('is a chip after Technology', () => {
    const ids = TOPICS.map((t) => t.id);
    expect(ids[ids.indexOf('tech') + 1]).toBe('ai');
    expect(topicLabel('ai')).toBe('AI');
  });

  it('recognises headlines about AI by name, not by loose words', () => {
    for (const t of ['OpenAI reportedly sees major revenue slowdown', 'Gemini Notebook upgrade promises 93% fewer hallucinations', 'How AI is changing search',
      'A.I. chatbots at work', 'GPT-6.3 now understands video', 'New LLMs beat benchmarks', 'Anthropic interviewed 490,000 people', 'Nano Banana 3 brings control to images']) {
      expect(isAi(item('x', t)), t).toBe(true);
    }
    for (const t of ['Mainline kernel 7.4-rc6 released', 'Said it would wait', 'Hawaii volcano erupts', 'Llama sightings spike at a petting zoo', 'Mistral winds hit the coast', 'Sora Electronics launches a TV', 'The model year 2027 Civic review', 'Apple explains the new Custom EQ']) {
      expect(isAi(item('x', t)), t).toBe(false);
    }
  });

  it('lists only the Technology stories about AI, newest first', () => {
    const feed: Feed = {
      generated: '2026-11-16T11:00:00Z',
      items: [item('a', 'OpenAI ships a new model'), item('b', 'A new phone camera'), item('c', 'AI in the business section', 'business'), item('d', 'Claude gets memory')],
      clusters: [],
    };
    expect(stories(feed, 'ai').map((s) => s.item.id).sort()).toEqual(['a', 'd']);
    expect(stories(feed, 'tech').map((s) => s.item.id)).toEqual(['b']);  // Technology is the rest: no AI story is in both chips
    expect(stories(feed, 'all').map((s) => s.item.id).sort()).toEqual(['a', 'b', 'c', 'd']);  // For you still sees every story
  });

  it('counts a story when a member headline is about AI, though the lead is not', () => {
    const lead = { ...item('l', 'Google unveils new Pixel feature'), cluster: 'c1' };
    const member = { ...item('m', 'Gemini powers the new Pixel feature'), cluster: 'c1' };
    const feed: Feed = { generated: '2026-11-16T11:00:00Z', items: [lead, member], clusters: [{ id: 'c1', title: lead.title, topic: 'tech', lead: 'l', published: lead.published, sources: 2, items: ['l', 'm'] }] };
    expect(stories(feed, 'ai').map((s) => s.item.id)).toEqual(['l']);
    expect(stories(feed, 'tech')).toEqual([]);  // so the same story is not in Technology as well
  });
});

describe('catch me up', () => {
  const NOW = new Date('2026-11-17T18:00:00Z');
  const SINCE = Date.parse('2026-11-17T12:00:00Z');
  const TITLES = ['Volcano erupts near Naples harbor', 'Senate passes farm subsidy bill', 'Rail strike halts German freight', 'Chipmaker unveils quantum processor',
    'Wildfire forces Oregon evacuations', 'Central bank trims lending rate', 'Museum recovers stolen Vermeer painting'];
  const made = (n: number, sources: number, at = '2026-11-17T15:00:00Z'): Story => ({
    item: { id: `s${n}`, title: TITLES[n] ?? `t${n}`, url: `https://x/${n}`, summary: '', published: at, source: 'a', topic: 'us' }, cluster: undefined, sources,
  });
  const ids = (list: Story[]) => list.map((s) => s.item.id);
  const card = (since = SINCE) => ({ since, at: NOW.getTime() });
  const none: Feed = { generated: NOW.toISOString(), items: [], clusters: [] };
  const pick = (list: Story[], seen?: ReturnType<typeof seenStories>) => catchUp(none, list, card(), seen);

  it('lists the newest-since-the-visit stories with the most outlets, five at most', () => {
    const list = [made(0, 2), made(1, 7), made(2, 3), made(3, 9, '2026-11-17T11:00:00Z'), made(4, 1), made(5, 4), made(6, 5), made(3, 6)];
    expect(ids(pick(list))).toEqual(['s1', 's3', 's6', 's5', 's2']);
    expect(pick(list)).toHaveLength(CATCH_UP_SIZE);
  });
  it('breaks a tie by the newer story', () => {
    expect(ids(pick([made(0, 2, '2026-11-17T13:00:00Z'), made(1, 2, '2026-11-17T16:00:00Z'), made(2, 2)]))).toEqual(['s1', 's2', 's0']);
  });
  it('is empty when fewer than three qualify, and passes over what is already seen', () => {
    const list = [made(0, 2), made(1, 2), made(2, 2)];
    expect(pick(list.slice(0, 2))).toEqual([]);
    const seen = seenStories();
    seen.add(made(0, 2));
    expect(pick(list, seen)).toEqual([]);
  });

  const feed: Feed = {
    generated: NOW.toISOString(),
    items: TITLES.flatMap((title, n) => ['AP', 'BBC'].map((source): Item => ({
      id: `${n}-${source}`, title, url: `https://x/${n}/${source}`, summary: '', published: '2026-11-17T15:00:00Z', source, topic: 'us', cluster: `c${n}`,
    }))),
    clusters: TITLES.map((title, n) => ({ id: `c${n}`, title, topic: 'us', lead: `${n}-AP`, published: '2026-11-17T15:00:00Z', sources: 2, items: [`${n}-AP`, `${n}-BBC`] })),
  };
  const page = (f: Feed, since?: number) => forYou(f, stories(f, 'all'), NOW, [], [], since === undefined ? undefined : card(since));

  it('shows no story twice on For you', () => {
    const { lead, caughtUp, brief, grouped } = page(feed, SINCE);
    expect(caughtUp).toHaveLength(5);
    const shown = [lead, ...caughtUp, ...brief, ...grouped.flatMap((g) => [g.lead, ...g.more])].flatMap((s) => (s ? [s.item.id] : []));
    expect(new Set(shown).size).toBe(shown.length);
  });
  it('leaves For you as it was without a last visit, or with too few to list', () => {
    const plain = page(feed);
    expect(plain.caughtUp).toEqual([]);
    const few = page(feed, Date.parse('2026-11-17T17:00:00Z'));  // nothing is newer
    expect(few.caughtUp).toEqual([]);
    expect(ids(few.brief)).toEqual(ids(plain.brief));
  });
  it('respects hidden sources and muted words', () => {
    expect(page(withoutSources(feed, ['BBC']), SINCE).caughtUp).toEqual([]);  // one outlet left per story
    const muted = page(withoutMuted(feed, ['volcano', 'senate']), SINCE);
    expect(muted.caughtUp.map((s) => s.item.title).filter((t) => /Volcano|Senate/.test(t))).toEqual([]);
  });

  const rows = (f: Feed, c: Parameters<typeof catchUp>[2]) => catchUp(f, stories(f, 'all'), c).map((s) => s.cluster?.id);
  const withItem = (over: Partial<Item>): Feed => ({ ...feed, items: [...feed.items, { ...(feed.items[0] as Item), id: 'extra', source: 'NPR', ...over }] });

  it('leaves out a story that began before the last visit, however new its lead, or after this one started', () => {
    expect(rows(feed, card())).toContain('c0');
    expect(rows(withItem({ published: '2026-11-17T09:00:00Z' }), card())).not.toContain('c0');
    expect(rows(feed, { since: SINCE, at: Date.parse('2026-11-17T14:00:00Z') })).toEqual([]);
  });
  it('keeps chosen rows in order, following a story to a new lead and dropping one that is gone', () => {
    const chosen = { ...card(), ids: ['3-BBC', '1-AP', 'gone', '0-AP'] };
    expect(rows(feed, chosen)).toEqual(['c3', 'c1', 'c0']);
    const grown: Feed = { ...feed, clusters: feed.clusters.map((c) => (c.id === 'c0' ? { ...c, lead: 'extra', sources: 9 } : c)) };
    expect(rows({ ...grown, items: withItem({}).items }, chosen)).toEqual(['c3', 'c1', 'c0']);
  });
  it('moves the top story, not the chosen rows, when the two would be the same', () => {
    const top = page(feed).lead as Story;
    const chosen = { ...card(), ids: [top.item.id] };
    const { lead, caughtUp } = forYou(feed, stories(feed, 'all'), NOW, [], [], chosen);
    expect(ids(caughtUp)).toEqual([top.item.id]);
    expect(lead?.item.id).not.toBe(top.item.id);
  });
});
