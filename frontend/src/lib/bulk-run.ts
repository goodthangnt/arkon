/** Does the same to several documents, one request at a time. */

// Node runs the tests on this file directly and needs the file extension.
// @ts-expect-error -- TypeScript refuses ".ts" in an import, but still reads the types
import { serverMsg } from "./i18n/core.ts";

export type BulkResult<T> = {
  item: T;
  /** "unknown": the request got no answer, so the server may or may not have done it. */
  outcome: "done" | "failed" | "unknown" | "not_started";
  /** HTTP status of a refusal. */
  status?: number;
  /** Ready to show, or in English for serverText(). */
  error?: string;
};

type Failure = { status?: number; timedOut?: boolean; message?: string } | null;

/**
 * Returns one result per item, in order. An error does not stop the run, except when every
 * other request would fail too: the session ended, or the server cannot be reached.
 */
export async function runBulk<T>(
  items: readonly T[],
  send: (item: T) => Promise<unknown>,
  { onProgress, shouldStop, currentUser }: {
    onProgress: (finished: number) => void;
    shouldStop: () => boolean;
    /** Id of whoever is signed in; another tab may change that during the run. */
    currentUser: () => string | null;
  },
): Promise<BulkResult<T>[]> {
  const owner = currentUser();
  const results: BulkResult<T>[] = [];
  let over = false;
  for (const item of items) {
    if (over || shouldStop()) {
      results.push({ item, outcome: "not_started" });
      continue;
    }
    if (currentUser() !== owner) {
      over = true;
      results.push({ item, outcome: "not_started", error: serverMsg("Another account is signed in now.") });
      continue;
    }
    try {
      await send(item);
      results.push({ item, outcome: "done" });
    } catch (err) {
      const { status, timedOut, message: error } = (err as Failure) ?? {};
      results.push(status === 0 ? { item, outcome: "unknown", error } : { item, outcome: "failed", status, error });
      over = status === 401 || (status === 0 && !timedOut);
    }
    onProgress(results.length);
  }
  return results;
}
