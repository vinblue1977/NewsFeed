import { afterEach, describe, expect, it, vi } from 'vitest';
import { FAILED, MAX_PULL, MAX_SPIN_MS, MIN_SPIN_MS, NOTHING_NEW, PRICES_CURRENT, pullDistance, pullMessage, settle, shouldRefresh, TRIGGER, UPDATED } from './pull';

describe('pull to refresh', () => {
  it('ignores upward and sideways moves', () => {
    expect(pullDistance(-30, 0)).toBe(0);
    expect(pullDistance(0, 0)).toBe(0);
    expect(pullDistance(20, 60)).toBe(0);
  });
  it('follows the finger up to a limit', () => {
    expect(pullDistance(40, 5)).toBe(40);
    expect(pullDistance(1000, 0)).toBe(MAX_PULL);
  });
  it('refreshes only past the trigger distance', () => {
    expect(shouldRefresh(TRIGGER - 1)).toBe(false);
    expect(shouldRefresh(TRIGGER)).toBe(true);
  });
});

describe('the line after a pull', () => {
  it('says updated when the stamp changed', () => {
    expect(pullMessage('2026-12-11T10:00:00Z', '2026-12-11T10:15:00Z')).toBe(UPDATED);
    expect(pullMessage(undefined, '2026-12-11T10:15:00Z')).toBe(UPDATED);  // nothing was on screen before
    expect(pullMessage('2026-12-11T10:00:00Z', '2026-12-11T10:15:00Z', true)).toBe(UPDATED);
  });
  it('says nothing new when the stamp is the same', () => {
    expect(pullMessage('2026-12-11T10:00:00Z', '2026-12-11T10:00:00Z')).toBe(NOTHING_NEW);
    expect(pullMessage('2026-12-11T10:00:00Z', '2026-12-11T10:00:00Z', true)).toBe(PRICES_CURRENT);
  });
  it('says it failed when nothing came back', () => {
    expect(pullMessage('2026-12-11T10:00:00Z', undefined)).toBe(FAILED);
    expect(pullMessage(undefined, undefined, true)).toBe(FAILED);
  });
});

describe('settle', () => {
  afterEach(() => { vi.useRealTimers(); });

  it('keeps spinning for the minimum time after a quick answer', async () => {
    vi.useFakeTimers();
    let done: string | undefined;
    void settle(Promise.resolve(UPDATED)).then((m) => { done = m; });
    await vi.advanceTimersByTimeAsync(MIN_SPIN_MS - 1);
    expect(done).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(done).toBe(UPDATED);
  });
  it('waits for a slow answer', async () => {
    vi.useFakeTimers();
    let done: string | undefined;
    void settle(new Promise((resolve) => { setTimeout(() => resolve(NOTHING_NEW), 3000); })).then((m) => { done = m; });
    await vi.advanceTimersByTimeAsync(2999);
    expect(done).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(done).toBe(NOTHING_NEW);
  });
  it('gives up at the time limit', async () => {
    vi.useFakeTimers();
    let done: string | undefined;
    void settle(new Promise(() => undefined)).then((m) => { done = m; });
    await vi.advanceTimersByTimeAsync(MAX_SPIN_MS);
    expect(done).toBe(FAILED);
  });
  it('treats a thrown load as a failure', async () => {
    vi.useFakeTimers();
    const result = settle(Promise.reject(new Error('offline')));
    await vi.advanceTimersByTimeAsync(MIN_SPIN_MS);
    await expect(result).resolves.toBe(FAILED);
  });
  it('passes on no line', async () => {
    vi.useFakeTimers();
    const result = settle(Promise.resolve(undefined));
    await vi.advanceTimersByTimeAsync(MIN_SPIN_MS);
    await expect(result).resolves.toBeUndefined();
  });
});
