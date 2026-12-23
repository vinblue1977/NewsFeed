import { describe, expect, it } from 'vitest';

import { chipScrollLeft } from './chips';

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
