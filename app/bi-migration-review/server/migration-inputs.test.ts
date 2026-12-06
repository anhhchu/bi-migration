import { describe, expect, it } from 'vitest';
import {
  DATASOURCES_FOLDER as datasources,
  MAPPINGS_FOLDER as mappings,
  countTableauFiles,
  inputFilesInFolder,
  migrationNameFromInput,
} from './migration-inputs';

const folder = '/Volumes/main/raw/tableau_inputs/sales-q4/datasources';

describe('inputFilesInFolder', () => {
  it('lists the files that are in the folder now, sorted by name', () => {
    expect(
      inputFilesInFolder(folder, datasources, [
        { name: 'Sales.tdsx', path: `${folder}/Sales.tdsx`, file_size: 2048 },
        { path: `${folder}/Finance.twbx`, file_size: 10 },
      ])
    ).toEqual([
      {
        name: 'Finance.twbx',
        sizeBytes: 10,
        status: 'uploaded',
        kind: 'Tableau datasource',
        volumePath: `${folder}/Finance.twbx`,
      },
      {
        name: 'Sales.tdsx',
        sizeBytes: 2048,
        status: 'uploaded',
        kind: 'Tableau datasource',
        volumePath: `${folder}/Sales.tdsx`,
      },
    ]);
  });

  it('leaves out subfolders and files the workflow does not read', () => {
    const files = inputFilesInFolder('/Volumes/main/raw/tableau_inputs/sales-q4/mappings', mappings, [
      { name: 'archive', is_directory: true },
      { name: '.DS_Store', file_size: 6 },
      { name: 'table-mapping.yaml', file_size: 300 },
    ]);
    expect(files.map((file) => [file.name, file.kind])).toEqual([['table-mapping.yaml', 'Mapping evidence']]);
  });

  it('returns nothing for an empty folder', () => {
    expect(inputFilesInFolder(folder, datasources, [])).toEqual([]);
  });
});

describe('countTableauFiles', () => {
  const tree: Record<string, Array<{ name: string; path: string; is_directory?: boolean }>> = {
    '/Volumes/main/raw/tableau': [
      { name: 'Sales.tdsx', path: '/Volumes/main/raw/tableau/Sales.tdsx' },
      { name: 'hr', path: '/Volumes/main/raw/tableau/hr', is_directory: true },
      { name: 'table-mapping.yaml', path: '/Volumes/main/raw/tableau/table-mapping.yaml' },
    ],
    '/Volumes/main/raw/tableau/hr': [
      { name: 'People.twbx', path: '/Volumes/main/raw/tableau/hr/People.twbx' },
      { name: 'Payroll.tds', path: '/Volumes/main/raw/tableau/hr/Payroll.tds' },
    ],
  };
  const list = (folder: string) =>
    folder in tree ? Promise.resolve(tree[folder]) : Promise.reject(new Error('Not found'));

  it('counts Tableau files in subfolders too', async () => {
    await expect(countTableauFiles(list, '/Volumes/main/raw/tableau')).resolves.toBe(3);
  });

  it('stops listing after the folder limit', async () => {
    await expect(countTableauFiles(list, '/Volumes/main/raw/tableau', 1)).resolves.toBe(1);
  });

  it('returns null when the folder cannot be listed', async () => {
    await expect(countTableauFiles(list, '/Volumes/main/raw/missing')).resolves.toBeNull();
  });
});

describe('migrationNameFromInput', () => {
  it('names a run after its migration folder', () => {
    expect(migrationNameFromInput('/Volumes/main/bi/migration_inputs/upload-test')).toBe('upload-test');
    expect(migrationNameFromInput('/Volumes/main/bi/migration_inputs/upload-test/datasources/')).toBe('upload-test');
    expect(migrationNameFromInput('/Volumes/main/tableau/bi-migrations/upload-test/inputs')).toBe('upload-test');
    expect(migrationNameFromInput('/Volumes/main/bi/tableau_datasources')).toBe('tableau_datasources');
    expect(migrationNameFromInput(null)).toBeNull();
  });
});
