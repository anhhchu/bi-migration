/** Catalog Explorer address under `section`, or null if the workspace or three-part name is unusable. */
function explorerUrl(section: string, workspaceUrl: string | null | undefined, fullName: string | null | undefined) {
  if (!workspaceUrl || !fullName) return null;
  const parts = fullName
    .split('.')
    .map((part) => part.trim().replace(/^`|`$/g, ''))
    .filter(Boolean);
  if (parts.length !== 3) return null;
  return `${workspaceUrl.replace(/\/$/, '')}/explore/data/${section}${parts.map(encodeURIComponent).join('/')}`;
}

/** Catalog Explorer page for a Unity Catalog object such as a Metric View, or null if it cannot be built. */
export function catalogExplorerUrl(workspaceUrl: string | null | undefined, fullName: string | null | undefined) {
  return explorerUrl('', workspaceUrl, fullName);
}

/** The catalog.schema.volume name of a /Volumes path, or null if the path is not inside a Volume. */
export function volumeNameFromPath(volumePath: string | null | undefined) {
  const match = volumePath?.trim().match(/^\/Volumes\/([^/]+)\/([^/]+)\/([^/]+)/);
  return match ? `${match[1]}.${match[2]}.${match[3]}` : null;
}

/** Catalog Explorer page for a Volume such as catalog.schema.volume, or null if it cannot be built. */
export function catalogExplorerVolumeUrl(workspaceUrl: string | null | undefined, fullName: string | null | undefined) {
  return explorerUrl('volumes/', workspaceUrl, fullName);
}
