import { describe, expect, it } from 'vitest';
import releaseNotes from '../../../docs/RELEASE_NOTES.md?raw';
import { APP_VERSION, compareVersions, releaseVersions } from './release';

describe('release notes', () => {
  const releases = releaseVersions(releaseNotes);

  it('describe the release in package.json first', () => {
    expect(releases[0]?.version).toBe(APP_VERSION);
  });

  it('list releases newest first, each once and each dated', () => {
    for (const [index, release] of releases.entries()) {
      expect(Number.isNaN(Date.parse(release.date))).toBe(false);
      if (index > 0) {
        expect(compareVersions(releases[index - 1].version, release.version)).toBeGreaterThan(0);
        expect(releases[index - 1].date >= release.date).toBe(true);
      }
    }
  });
});

describe('releaseVersions', () => {
  it('reads only release headings', () => {
    const markdown =
      '# Release notes\n\n## 1.10.0 (2027-01-05)\n\n- New\n\n## Not a release\n\n## 1.9.2 (2026-12-20)\n';
    expect(releaseVersions(markdown)).toEqual([
      { version: '1.10.0', date: '2027-01-05' },
      { version: '1.9.2', date: '2026-12-20' },
    ]);
  });
});

describe('compareVersions', () => {
  it('compares each part as a number', () => {
    expect(compareVersions('1.10.0', '1.9.9')).toBeGreaterThan(0);
    expect(compareVersions('0.1.0', '0.1.1')).toBeLessThan(0);
    expect(compareVersions('2.0.0', '2.0.0')).toBe(0);
  });
});
