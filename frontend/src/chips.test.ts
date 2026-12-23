import { describe, expect, it } from 'vitest';

import { chipScrollLeft, rememberRow, revealSelected } from './chips';

const row = (scrollLeft: number) => ({ scrollLeft, width: 440 });

describe('chipScrollLeft', () => {
  it('scrolls a chip past the right edge into view', () => {
    expect(chipScrollLeft(row(0), { left: 529, width: 87 })).toBe(192);  // 529 + 87 + 16 - 440
  });

  it('scrolls a chip past the left edge into view', () => {
    expect(chipScrollLeft(row(200), { left: -100, width: 76 })).toBe(84);
    expect(chipScrollLeft(row(10), { left: 6, width: 76 })).toBe(0);
  });

  it('leaves the row alone when the chip is already in view', () => {
    expect(chipScrollLeft(row(50), { left: 16, width: 76 })).toBe(50);
    expect(chipScrollLeft(row(50), { left: 348, width: 76 })).toBe(50);
  });

  it('keeps the start of a chip wider than the row in view', () => {
    expect(chipScrollLeft(row(0), { left: 100, width: 500 })).toBe(84);
  });
});

/** A 440px row whose chips sit at fixed places in its content. */
function fakeRow(selected: { at: number } | undefined) {
  const row = {
    scrollLeft: 0,
    clientWidth: 440,
    chip: undefined as ReturnType<typeof fakeChip> | undefined,
    getBoundingClientRect: () => ({ left: 0, width: 440 }),
    querySelector: () => row.chip ?? null,
  };
  const fakeChip = (at: number) => ({ getBoundingClientRect: () => ({ left: at - row.scrollLeft, width: 80 }) });
  const select = (at: number) => { row.chip = fakeChip(at); };
  if (selected) select(selected.at);
  return Object.assign(row, { select });
}

describe('revealSelected', () => {
  it('keeps the row where it was left across a remount when the chip is in view there', () => {
    rememberRow('kept', 150);
    const row = fakeRow({ at: 480 });
    revealSelected(row, 'kept', null);
    expect(row.scrollLeft).toBe(150);
  });

  it('scrolls from the remembered place when the chip is out of view there', () => {
    rememberRow('far', 300);
    const row = fakeRow({ at: 100 });
    revealSelected(row, 'far', null);
    expect(row.scrollLeft).toBe(84);
  });

  it("leaves the user's own scrolling alone while the selected chip is the same", () => {
    const row = fakeRow({ at: 500 });
    const done = revealSelected(row, 'same', null);
    expect(row.scrollLeft).toBe(156);
    row.scrollLeft = 0;
    expect(revealSelected(row, 'same', done)).toBe(done);
    expect(row.scrollLeft).toBe(0);
  });

  it('scrolls when the selected chip first appears, or the selection moves to another', () => {
    const row = fakeRow(undefined);
    expect(revealSelected(row, 'late', null)).toBeNull();
    row.select(500);
    const done = revealSelected(row, 'late', null);
    expect(row.scrollLeft).toBe(156);
    row.select(20);
    revealSelected(row, 'late', done);
    expect(row.scrollLeft).toBe(4);
  });
});
