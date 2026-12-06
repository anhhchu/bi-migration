import { useEffect, useState } from 'react';

/** A Unity Catalog list, read as the signed-in user; null url reads nothing. */
export function useJson<T>(url: string | null) {
  const [state, setState] = useState<{ url: string | null; data: T | null; error: string | null }>({
    url: null,
    data: null,
    error: null,
  });
  useEffect(() => {
    if (!url) return;
    let cancelled = false;
    fetch(url)
      .then(async (response) => {
        const payload = (await response.json()) as T & { error?: string; detail?: string };
        if (!response.ok) {
          throw new Error([payload.error, payload.detail].filter(Boolean).join(' ') || 'Unity Catalog is unavailable.');
        }
        if (!cancelled) setState({ url, data: payload, error: null });
      })
      .catch((error: unknown) => {
        if (!cancelled) setState({ url, data: null, error: error instanceof Error ? error.message : String(error) });
      });
    return () => {
      cancelled = true;
    };
  }, [url]);
  const current = url !== null && state.url === url;
  return { data: current ? state.data : null, error: current ? state.error : null, loading: url !== null && !current };
}
