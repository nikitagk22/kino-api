interface Entry<T> {
  value: Promise<T>;
  expiresAt: number;
}

const entries = new Map<string, Entry<unknown>>();
// 64 entries were evicted by one catalog/search burst on a two-replica API,
// so identical requests alternated cold/warm. Keep a working set per replica.
const maxEntries = 1024;

export function memoizeAsync<T>(key: string, ttlMs: number, loader: () => Promise<T>): Promise<T> {
  const now = Date.now();
  const current = entries.get(key) as Entry<T> | undefined;
  if (current && current.expiresAt > now) return current.value;

  const value = loader().catch((cause) => {
    entries.delete(key);
    throw cause;
  });
  entries.delete(key);
  entries.set(key, { value, expiresAt: now + ttlMs });
  while (entries.size > maxEntries) entries.delete(entries.keys().next().value!);
  return value;
}
