import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const css = readFileSync(resolve(__dirname, 'theme.css'), 'utf8');

function blockBody(selector: string): string {
  const start = css.indexOf(`${selector} {`);
  if (start < 0) throw new Error(`selector not found: ${selector}`);
  const open = css.indexOf('{', start);
  let depth = 0;
  for (let i = open; i < css.length; i += 1) {
    if (css[i] === '{') depth += 1;
    if (css[i] === '}') {
      depth -= 1;
      if (depth === 0) return css.slice(open + 1, i);
    }
  }
  throw new Error(`unterminated block: ${selector}`);
}

function tokens(body: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const m of body.matchAll(/--([a-z0-9-]+):\s*([^;]+);/g)) out[m[1] as string] = (m[2] as string).trim();
  return out;
}

const light = tokens(blockBody(':root'));
const dark = { ...light, ...tokens(blockBody(":root[data-theme='dark']")) };
const darkViaMedia = { ...light, ...tokens(blockBody(":root:not([data-theme='light'])")) };

function channel(c: number): number {
  const s = c / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}
function luminance(hex: string): number {
  const h = hex.replace('#', '');
  const [r, g, b] = [0, 2, 4].map((i) => channel(parseInt(h.slice(i, i + 2), 16))) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}
function hexHue(hex: string): number {
  const h = hex.replace('#', '');
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255) as [number, number, number];
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const d = max - min;
  if (d === 0) return 0;
  let hue = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  hue *= 60;
  return hue < 0 ? hue + 360 : hue;
}

const themes = { light, dark } as const;

describe('theme tokens', () => {
  it('the prefers-color-scheme dark block matches the manual dark block exactly', () => {
    const manual = tokens(blockBody(":root[data-theme='dark']"));
    const media = tokens(blockBody(":root:not([data-theme='light'])"));
    expect(media).toEqual(manual);
    expect(Object.keys(manual).length).toBeGreaterThan(20);
  });

  it('defines every token in dark that light defines as a colour', () => {
    const colourKeys = Object.entries(light)
      .filter(([, v]) => v.startsWith('#'))
      .map(([k]) => k);
    for (const k of colourKeys) expect(dark[k], `dark --${k}`).toBeDefined();
    expect(darkViaMedia).toEqual(dark);
  });

  for (const [name, t] of Object.entries(themes)) {
    describe(name, () => {
      const need = (k: string): string => {
        const v = t[k];
        if (!v || !v.startsWith('#')) throw new Error(`--${k} is not a hex colour in ${name}`);
        return v;
      };

      it.each([
        ['text', 'bg', 4.5],
        ['text', 'surface', 4.5],
        ['text-2', 'surface', 4.5],
        ['text-muted', 'bg', 4.5],
        ['text-muted', 'surface', 4.5],
        ['text-muted', 'surface-2', 4.5],
        ['accent-fg', 'accent', 4.5],
        ['accent-fg', 'accent-hover', 4.5],
        ['link', 'surface', 4.5],
        ['accent-soft-fg', 'accent-soft', 4.5],
        ['info-soft-fg', 'info-soft', 4.5],
        ['warn-soft-fg', 'warn-soft', 4.5],
        ['danger-soft-fg', 'danger-soft', 4.5],
        ['danger', 'surface', 4.5],
        ['focus-ring', 'bg', 3],
        ['focus-ring', 'surface', 3],
        ['border-strong', 'surface', 3],
        ['state-rest-border', 'surface', 3],
        ['state-class-border', 'surface', 3],
        ['state-future-border', 'surface', 3],
      ])('%s on %s has contrast >= %s', (fg, bg, min) => {
        expect(contrast(need(fg), need(bg))).toBeGreaterThanOrEqual(min);
      });

      it('heat ramp gets monotonically stronger against the card surface, one hue, light end >= 2:1', () => {
        const surface = need('surface');
        const ratios = [1, 2, 3, 4].map((l) => contrast(need(`heat-${l}`), surface));
        for (let i = 1; i < ratios.length; i += 1) {
          expect(ratios[i] as number).toBeGreaterThan((ratios[i - 1] as number) + 0.3);
        }
        expect(ratios[0] as number).toBeGreaterThanOrEqual(2);
        const hues = [1, 2, 3, 4].map((l) => hexHue(need(`heat-${l}`)));
        expect(Math.max(...hues) - Math.min(...hues)).toBeLessThan(8);
      });

      it('level 0 (no records) is distinguishable from level 1 but is not part of the ramp', () => {
        expect(contrast(need('heat-0'), need('heat-1'))).toBeGreaterThanOrEqual(1.5);
        expect(contrast(need('heat-0'), need('surface'))).toBeLessThan(contrast(need('heat-1'), need('surface')));
      });

      it('never uses a red hue for empty, rest, class or future states', () => {
        for (const k of Object.keys(t).filter((key) => /^(heat-0|state-)/.test(key) && t[key]?.startsWith('#'))) {
          const hue = hexHue(need(k));
          const isReddish = hue < 20 || hue > 340;
          const chroma = Math.max(...[1, 3, 5].map((i) => parseInt(need(k).slice(i, i + 2), 16))) -
            Math.min(...[1, 3, 5].map((i) => parseInt(need(k).slice(i, i + 2), 16)));
          expect(isReddish && chroma > 24, `--${k} (${need(k)}) looks red`).toBe(false);
        }
      });
    });
  }

  it('respects reduced motion and defines visible focus styles', () => {
    expect(css).toContain('prefers-reduced-motion: reduce');
    expect(css).toContain(':focus-visible');
  });
});
