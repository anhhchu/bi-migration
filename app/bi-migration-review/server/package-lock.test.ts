import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

type Lock = { packages?: Record<string, { resolved?: string }> };

describe('package-lock.json', () => {
  it('downloads every package from the public npm registry', () => {
    // An install on a machine whose npm uses a private mirror writes that mirror's address into the lock, and the
    // App build in other workspaces then downloads from it. The mirror may refuse a package to the build.
    const lock = JSON.parse(readFileSync(path.resolve(__dirname, '../package-lock.json'), 'utf8')) as Lock;
    const elsewhere = Object.entries(lock.packages ?? {})
      .filter(
        ([, item]) => item.resolved?.startsWith('http') && !item.resolved.startsWith('https://registry.npmjs.org/')
      )
      .map(([name, item]) => `${name}: ${item.resolved}`);
    expect(elsewhere).toEqual([]);
  });
});
