export type Theme = 'light' | 'dark';

/** Where the chosen theme is saved. The script in index.html reads it before first paint. */
export const THEME_STORAGE_KEY = 'bi-migration-review:theme';

/** The theme the toggle switches to from the one shown now. */
export function otherTheme(shown: string | undefined): Theme {
  return shown === 'dark' ? 'light' : 'dark';
}
