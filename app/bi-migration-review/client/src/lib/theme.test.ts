import { describe, expect, it } from 'vitest';
import appkitCss from '@databricks/appkit-ui/styles.css?raw';
import indexHtml from '../../index.html?raw';
import brandCss from '../brand-tokens.css?raw';
import appCss from '../index.css?raw';
import { otherTheme, THEME_STORAGE_KEY } from './theme';

const prePaintScript = indexHtml.match(/<script>([\s\S]*?)<\/script>/)?.[1] ?? '';

/** Runs the index.html pre-paint script against a stand-in browser. */
function themeOnLoad(saved: string | null, prefersDark: boolean, storageFails = false) {
  const classes: string[] = [];
  const root = { classList: { add: (name: string) => classes.push(name) }, style: { colorScheme: '' } };
  const localStorage = {
    getItem: (key: string) => {
      if (storageFails) throw new Error('storage blocked');
      return key === THEME_STORAGE_KEY ? saved : null;
    },
  };
  const matchMedia = (query: string) => ({ matches: prefersDark && query === '(prefers-color-scheme: dark)' });
  // eslint-disable-next-line @typescript-eslint/no-implied-eval -- runs the real inline script from index.html
  const run = new Function('localStorage', 'matchMedia', 'document', prePaintScript) as (
    storage: typeof localStorage,
    media: typeof matchMedia,
    doc: { documentElement: typeof root }
  ) => void;
  run(localStorage, matchMedia, { documentElement: root });
  return { classes, colorScheme: root.style.colorScheme };
}

describe('theme', () => {
  it('applies the theme saved under the toggle key', () => {
    expect(themeOnLoad('dark', false)).toEqual({ classes: ['dark'], colorScheme: 'dark' });
    expect(themeOnLoad('light', true)).toEqual({ classes: ['light'], colorScheme: 'light' });
  });

  it('opens light until dark is picked, even when the OS appearance is dark', () => {
    expect(themeOnLoad(null, true)).toEqual({ classes: ['light'], colorScheme: 'light' });
    expect(themeOnLoad(null, false)).toEqual({ classes: ['light'], colorScheme: 'light' });
    expect(themeOnLoad('system', true)).toEqual({ classes: ['light'], colorScheme: 'light' });
  });

  it('falls back to light when storage is unavailable', () => {
    expect(themeOnLoad('dark', true, true)).toEqual({ classes: ['light'], colorScheme: 'light' });
  });

  it('defines every CSS variable the app stylesheets use, so no color silently drops out', () => {
    const defined = new Set(
      [appkitCss, brandCss, appCss].flatMap((css) => [...css.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]))
    );
    const used = new Set([brandCss, appCss].flatMap((css) => [...css.matchAll(/var\((--[\w-]+)/g)].map((m) => m[1])));
    expect([...used].filter((name) => !defined.has(name))).toEqual([]);
  });

  it('toggles to the other theme, and to dark before a theme resolves', () => {
    expect(otherTheme('light')).toBe('dark');
    expect(otherTheme('dark')).toBe('light');
    expect(otherTheme(undefined)).toBe('dark');
  });
});
