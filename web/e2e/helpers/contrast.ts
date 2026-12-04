import type { Locator } from '@playwright/test';

/** Effective WCAG contrast of an element's text against its first opaque rendered background. */
export const contrastRatio = (locator: Locator): Promise<number> =>
  locator.evaluate((element) => {
    const rgba = (value: string): [number, number, number, number] => {
      const parts = value.match(/[\d.]+/g)?.map(Number) ?? [];
      if (parts.length !== 3 && parts.length !== 4) throw new Error(`unsupported rendered color: ${value}`);
      return [parts[0]!, parts[1]!, parts[2]!, parts[3] ?? 1];
    };
    const foreground = rgba(getComputedStyle(element).color);
    if (foreground[3] !== 1) throw new Error('text color is not opaque');
    let background: [number, number, number, number] | null = null;
    for (let node: Element | null = element; node !== null; node = node.parentElement) {
      const candidate = rgba(getComputedStyle(node).backgroundColor);
      if (candidate[3] === 0) continue;
      if (candidate[3] !== 1) throw new Error('effective background is not opaque');
      background = candidate;
      break;
    }
    if (background === null) throw new Error('no opaque rendered background');
    const luminance = ([red, green, blue]: readonly [number, number, number, number]): number => {
      const linear = [red, green, blue].map((channel) => {
        const value = channel / 255;
        return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * linear[0]! + 0.7152 * linear[1]! + 0.0722 * linear[2]!;
    };
    const text = luminance(foreground);
    const surface = luminance(background);
    return (Math.max(text, surface) + 0.05) / (Math.min(text, surface) + 0.05);
  });
