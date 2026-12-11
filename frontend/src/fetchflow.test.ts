import { afterEach, describe, expect, it, vi } from 'vitest';
import { declinedMessage, fetchedMessage, isNewer, newStoryCount, waitForNewer, ALREADY_CURRENT, FETCH_FAILED, LIMIT_REACHED } from './fetchflow';
import type { Feed } from './types';

const feed = (generated: string): Feed => ({ generated, items: [], clusters: [], sources: {} }) as unknown as Feed;

describe('isNewer', () => {
  it('compares times, not text', () => {
    expect(isNewer('2026-12-11T10:05:00+00:00', '2026-12-11T10:00:00+00:00')).toBe(true);
    expect(isNewer('2026-12-11T10:00:00+00:00', '2026-12-11T10:00:00+00:00')).toBe(false);
    expect(isNewer('2026-12-11T09:00:00+00:00', '2026-12-11T10:00:00+00:00')).toBe(false);
    expect(isNewer('2026-12-11T10:00:00Z', undefined)).toBe(true);
    expect(isNewer('b', 'a')).toBe(true);
    expect(isNewer('a', 'a')).toBe(false);
  });
});

describe('newStoryCount and the line it makes', () => {
  it('counts only ids that were not on screen', () => {
    expect(newStoryCount(new Set(['a', 'b']), [{ id: 'a' }, { id: 'c' }, { id: 'd' }])).toBe(2);
    expect(newStoryCount(new Set(['a']), [{ id: 'a' }])).toBe(0);
  });
  it('says one story, many stories, or nothing since the old time', () => {
    expect(fetchedMessage(1, undefined)).toBe('1 new story');
    expect(fetchedMessage(7, undefined)).toBe('7 new stories');
    expect(fetchedMessage(0, new Date(2026, 11, 11, 15, 7).toISOString())).toMatch(/^Nothing new since 3:07 PM$/);
    expect(fetchedMessage(0, undefined)).toBe('Nothing new');
    expect(fetchedMessage(0, 'junk')).toBe('Nothing new');
  });
});

describe('declinedMessage', () => {
  it('maps the server answers', () => {
    expect(declinedMessage('fresh')).toBe(ALREADY_CURRENT);
    expect(declinedMessage('limit')).toBe(LIMIT_REACHED);
    expect(declinedMessage('error')).toBe(FETCH_FAILED);
    expect(declinedMessage(undefined)).toBe(FETCH_FAILED);
    expect(declinedMessage('started')).toBeUndefined();
  });
});

describe('waitForNewer', () => {
  afterEach(() => vi.useRealTimers());

  it('stops at the first newer feed, checking every 5 s', async () => {
    vi.useFakeTimers();
    const probe = vi.fn()
      .mockResolvedValueOnce(feed('10:00'))
      .mockRejectedValueOnce(new Error('weak signal'))
      .mockResolvedValueOnce(feed('10:05'));
    const result = waitForNewer(probe, '10:00');
    await vi.advanceTimersByTimeAsync(4999);
    expect(probe).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(probe).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(10_000);
    expect((await result)?.generated).toBe('10:05');
    expect(probe).toHaveBeenCalledTimes(3);
  });

  it('gives up after 60 s with 12 checks', async () => {
    vi.useFakeTimers();
    const probe = vi.fn().mockResolvedValue(feed('10:00'));
    const result = waitForNewer(probe, '10:00');
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await result).toBeUndefined();
    expect(probe).toHaveBeenCalledTimes(12);
  });

  it('stops when cancelled, without another request', async () => {
    vi.useFakeTimers();
    let stop = false;
    const probe = vi.fn().mockResolvedValue(feed('10:00'));
    const result = waitForNewer(probe, '10:00', () => stop);
    await vi.advanceTimersByTimeAsync(5000);
    stop = true;
    await vi.advanceTimersByTimeAsync(5000);
    expect(await result).toBeUndefined();
    expect(probe).toHaveBeenCalledTimes(1);
  });
});
