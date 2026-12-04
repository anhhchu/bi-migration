import { describe, expect, it } from 'vitest';
import { catalogExplorerUrl, catalogExplorerVolumeUrl, volumeNameFromPath } from './catalog-links';

describe('catalogExplorerUrl', () => {
  it('links a three-part name to Catalog Explorer', () => {
    expect(catalogExplorerUrl('https://example.cloud.databricks.com/', 'main.bi_migration.sales_candidate')).toBe(
      'https://example.cloud.databricks.com/explore/data/main/bi_migration/sales_candidate'
    );
  });

  it('strips backticks and encodes unusual characters', () => {
    expect(catalogExplorerUrl('https://w.example', '`my-catalog`.`gold`.`sales view`')).toBe(
      'https://w.example/explore/data/my-catalog/gold/sales%20view'
    );
  });

  it('returns null when the workspace or name is unusable', () => {
    expect(catalogExplorerUrl(null, 'a.b.c')).toBeNull();
    expect(catalogExplorerUrl('https://w.example', 'a.b')).toBeNull();
    expect(catalogExplorerUrl('https://w.example', undefined)).toBeNull();
  });
});

describe('catalogExplorerVolumeUrl', () => {
  it('links a three-part Volume name to its Catalog Explorer page', () => {
    expect(catalogExplorerVolumeUrl('https://w.example/', 'main.raw.tableau_inputs')).toBe(
      'https://w.example/explore/data/volumes/main/raw/tableau_inputs'
    );
  });

  it('returns null when the workspace or name is unusable', () => {
    expect(catalogExplorerVolumeUrl(null, 'a.b.c')).toBeNull();
    expect(catalogExplorerVolumeUrl('https://w.example', '/Volumes/a/b/c')).toBeNull();
    expect(catalogExplorerVolumeUrl('https://w.example', undefined)).toBeNull();
  });
});

describe('volumeNameFromPath', () => {
  it('reads the Volume of a folder or file path', () => {
    expect(volumeNameFromPath(' /Volumes/main/raw/tableau_inputs/sales-q4/datasources ')).toBe(
      'main.raw.tableau_inputs'
    );
    expect(volumeNameFromPath('/Volumes/main/raw/tableau_inputs')).toBe('main.raw.tableau_inputs');
  });

  it('returns null for a path outside a Volume', () => {
    expect(volumeNameFromPath('/Volumes/main/raw')).toBeNull();
    expect(volumeNameFromPath('dbfs:/tmp/inputs')).toBeNull();
    expect(volumeNameFromPath('')).toBeNull();
  });
});
