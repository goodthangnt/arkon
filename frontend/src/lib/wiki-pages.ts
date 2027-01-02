/**
 * The list of all wiki pages that the person may see, shared by the page tree, the start
 * page, the search and the editor, so that it is loaded once for all of them.
 */

export type WikiPagesState<T> = {
  pages: T[];
  /** No list yet. A reload in the background does not set this. */
  loading: boolean;
  /** Message of the last load if it failed. `pages` then holds the list before it. */
  error: string | null;
};

const FRESH_MS = 30_000;

export function createWikiPages<T>(
  fetchPages: () => Promise<T[]>,
  /** Id of whoever is signed in; another tab can change that. */
  currentUser: () => string | null,
  now: () => number = Date.now,
) {
  const initial: WikiPagesState<T> = { pages: [], loading: true, error: null };
  let state = initial;
  let owner: string | null = null;
  let loadedAt = -Infinity;
  let running = false;
  let again = false;
  let generation = 0; // clear() bumps it, so the answer of an older load is dropped
  const listeners = new Set<() => void>();

  const set = (next: WikiPagesState<T>) => {
    state = next;
    listeners.forEach((listener) => listener());
  };

  const clear = () => {
    generation += 1;
    running = again = false;
    loadedAt = -Infinity;
    set(initial);
  };

  const load = async (): Promise<void> => {
    if (owner !== currentUser()) clear();
    if (running) {
      again = true;
      return;
    }
    running = true;
    owner = currentUser();
    const mine = generation;
    do {
      again = false;
      let next: WikiPagesState<T>;
      try {
        next = { pages: await fetchPages(), loading: false, error: null };
      } catch (err) {
        next = { pages: state.pages, loading: false, error: err instanceof Error ? err.message : String(err) };
      }
      if (mine !== generation) return;
      // Somebody else signed in meanwhile, so nobody knows whose answer this is
      if (owner !== currentUser()) return load();
      if (!next.error) loadedAt = now();
      set(next);
    } while (again);
    running = false;
  };

  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    getState: () => state,
    initial,

    /** Somebody shows the list now. An older list stays on the screen while it is loaded again. */
    async ensure() {
      if (owner !== currentUser() || (!running && now() - loadedAt > FRESH_MS)) await load();
    },

    /** Pages changed. Without a view that shows the list, the next one loads it. */
    async refresh() {
      loadedAt = -Infinity;
      if (listeners.size > 0 || running) await load();
    },

    clear,
  };
}
