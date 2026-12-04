/** An input file as the Upload page lists it. */
export type MigrationInputFile = {
  name: string;
  sizeBytes: number;
  status: 'uploaded';
  kind: string;
  volumePath: string;
};

export type InputFolder = { folder: string; kind: string; pattern: RegExp };

/** The input folders the workflows read, the files each one uses, and how the Upload page labels them. */
export const INPUT_FOLDERS: InputFolder[] = [
  { folder: 'datasources', kind: 'Tableau datasource', pattern: /\.(tdsx?|twbx?)$/i },
  { folder: 'workbooks', kind: 'Tableau workbook', pattern: /\.twbx?$/i },
  { folder: 'mappings', kind: 'Mapping evidence', pattern: /\.(csv|ya?ml|json|md)$/i },
];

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
