import { describe, expect, it } from 'vitest';
import { INPUT_FOLDERS, inputFilesInFolder } from './migration-inputs';

const [datasources, , mappings] = INPUT_FOLDERS;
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
