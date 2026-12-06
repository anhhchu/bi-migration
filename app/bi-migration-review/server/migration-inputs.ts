/** Any text, CSV, YAML, or JSON file is read as a table list (YAML, JSON, and CSV also as a detailed table mapping). */
export const MAPPING_FILE = /\.(txt|csv|ya?ml|json)$/i;

/** An input file as the Upload page lists it. */
export type MigrationInputFile = {
  name: string;
  sizeBytes: number;
  status: 'uploaded';
  kind: string;
  volumePath: string;
};

export type InputFolder = { folder: string; kind: string; pattern: RegExp };

export const DATASOURCES_FOLDER: InputFolder = {
  folder: 'datasources',
  kind: 'Tableau datasource',
  pattern: /\.(tdsx?|twbx?)$/i,
};
export const WORKBOOKS_FOLDER: InputFolder = { folder: 'workbooks', kind: 'Tableau workbook', pattern: /\.twbx?$/i };
export const MAPPINGS_FOLDER: InputFolder = {
  folder: 'mappings',
  kind: 'Mapping evidence',
  pattern: /\.(txt|csv|ya?ml|json|md)$/i,
};

/** The input folders the workflows read, the files each one uses, and how the Upload page labels them. */
export const INPUT_FOLDERS = [DATASOURCES_FOLDER, WORKBOOKS_FOLDER, MAPPINGS_FOLDER];

type DirectoryEntry = { name?: string; path?: string; is_directory?: boolean; file_size?: number };

/** Supported files in one input folder, sorted by name; subfolders and other files are left out. */
export function inputFilesInFolder(
  folderPath: string,
  { kind, pattern }: InputFolder,
  entries: DirectoryEntry[]
): MigrationInputFile[] {
  return entries
    .filter((entry) => !entry.is_directory)
    .map((entry): MigrationInputFile => {
      const name = entry.name ?? (entry.path ?? '').split('/').pop() ?? '';
      return { name, sizeBytes: entry.file_size ?? 0, status: 'uploaded', kind, volumePath: `${folderPath}/${name}` };
    })
    .filter((file) => pattern.test(file.name))
    .sort((left, right) => left.name.localeCompare(right.name));
}

/**
 * Tableau files in a folder and its subfolders, which the workflow also searches, or null if the folder cannot be
 * listed. It lists at most `folderLimit` folders, so the count for a very large tree is a lower bound.
 */
export async function countTableauFiles(
  list: (folderPath: string) => Promise<DirectoryEntry[]>,
  root: string,
  folderLimit = 200
): Promise<number | null> {
  const rootEntries = await list(root).catch(() => null);
  if (!rootEntries) return null;
  let count = 0;
  let listed = 1;
  let level: Array<{ folder: string; entries: DirectoryEntry[] }> = [{ folder: root, entries: rootEntries }];
  while (level.length > 0) {
    const subfolders: string[] = [];
    for (const { folder, entries } of level) {
      count += inputFilesInFolder(folder, DATASOURCES_FOLDER, entries).length;
      for (const entry of entries) {
        if (entry.is_directory) subfolders.push((entry.path ?? `${folder}/${entry.name}`).replace(/\/+$/, ''));
      }
    }
    const next = subfolders.slice(0, Math.max(0, folderLimit - listed));
    listed += next.length;
    level = await Promise.all(next.map(async (folder) => ({ folder, entries: await list(folder).catch(() => []) })));
  }
  return count;
}

// Input folders named for what they hold, not for the migration: the migration is the folder above them.
const GENERIC_INPUT_FOLDERS = new Set(['datasources', 'mappings', 'inputs']);

/**
 * The migration a run is for, from its input folder, as the workflow names it (manifest.migration_name_from_input):
 * the folder's name, or the folder above datasources/ or inputs/.
 */
export function migrationNameFromInput(inputPath: string | null | undefined): string | null {
  const parts = (inputPath ?? '').split('/').filter(Boolean);
  while (parts.length > 1 && GENERIC_INPUT_FOLDERS.has(parts[parts.length - 1].toLowerCase())) parts.pop();
  return parts.length ? parts[parts.length - 1] : null;
}
