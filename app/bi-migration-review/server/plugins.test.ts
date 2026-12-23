import { readFileSync } from 'node:fs';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { parse } from 'yaml';
import { ResourceRegistry } from '@databricks/appkit';
import { appPlugins } from './plugins';

// The environment variables the deployed App gets: the names app.yaml binds.
const appYamlNames: string[] = (
  parse(readFileSync(path.join(__dirname, '..', 'app.yaml'), 'utf8')) as { env: Array<{ name: string }> }
).env.map((item) => item.name);

/** What AppKit's start-up check finds missing when only `names` are set, as createApp checks it in production. */
function missingWith(names: string[]): string[] {
  for (const name of names) process.env[name] = '1';
  const registry = new ResourceRegistry();
  registry.collectResources(appPlugins());
  return registry
    .validate()
    .missing.flatMap((resource) => Object.values(resource.fields ?? {}).map((field) => field.env ?? ''))
    .sort();
}

describe('app.yaml', () => {
  let saved: NodeJS.ProcessEnv;
  beforeEach(() => {
    // Only app.yaml's names count, not a developer's local .env.
    saved = { ...process.env };
    for (const name of Object.keys(process.env)) {
      if (name.startsWith('DATABRICKS_') || name.startsWith('DATASOURCE_')) delete process.env[name];
    }
  });
  afterEach(() => {
    process.env = saved;
  });

  it('binds every resource the App needs to start', () => {
    expect(missingWith(appYamlNames)).toEqual([]);
  });

  it('would catch a missing one, like DATABRICKS_JOB_ID', () => {
    expect(missingWith(appYamlNames.filter((name) => name !== 'DATABRICKS_JOB_ID'))).toEqual(['DATABRICKS_JOB_ID']);
  });
});
