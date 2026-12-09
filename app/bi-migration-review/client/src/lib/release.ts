import { version } from '../../../package.json';

/** The release this App build is, from package.json; docs/RELEASE_NOTES.md describes it. */
export const APP_VERSION = version;

const RELEASE_HEADING = /^## (\d+\.\d+\.\d+) \((\d{4}-\d{2}-\d{2})\)$/gm;

/** Each release in the release notes, newest first: its version and date, from `## 1.2.3 (2026-12-09)` headings. */
export function releaseVersions(markdown: string): Array<{ version: string; date: string }> {
  return Array.from(markdown.matchAll(RELEASE_HEADING), ([, releaseVersion, date]) => ({
    version: releaseVersion,
    date,
  }));
}

/** Orders two `major.minor.patch` versions: negative when `left` is older. */
export function compareVersions(left: string, right: string): number {
  const [a, b] = [left, right].map((value) => value.split('.').map(Number));
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}
