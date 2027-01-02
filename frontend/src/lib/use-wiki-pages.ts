import { useEffect, useSyncExternalStore } from "react";
import { api } from "@/lib/api";
import { currentUser } from "@/lib/document-uploads";
import { createWikiPages } from "@/lib/wiki-pages";
import type { WikiPageSummary } from "@/types/wiki";

const wikiPages = createWikiPages(
  () => api<WikiPageSummary[]>("/api/wiki/pages", { timeoutMs: 60_000 }),
  currentUser,
);

/** Call it after a change of a page, or of documents that have pages. */
export const refreshWikiPages = () => { void wikiPages.refresh(); };

/** Call it when a view opens again that stayed mounted. Loads the list if it is old. */
export const ensureWikiPages = () => { void wikiPages.ensure(); };

/** Call it when another person signs in, or nobody is signed in any more. */
export const clearWikiPages = wikiPages.clear;

/** All wiki pages that the person may see, the latest change first. */
export function useWikiPages() {
  const state = useSyncExternalStore(wikiPages.subscribe, wikiPages.getState, () => wikiPages.initial);
  useEffect(ensureWikiPages, []);
  return state;
}
