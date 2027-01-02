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

/** Status of a request that did not reach the server: no connection, or a message of the gateway. */
const NO_SERVER = [0, 502, 503];

/**
 * Returns one result per item, in order. An error does not stop the run, except when every
 * other request would fail too: the session ended, or the server cannot be reached.
 */
export async function runBulk<T>(
  items: readonly T[],
  send: (item: T) => Promise<unknown>,
  { owner, onProgress, shouldStop, currentUser }: {
    /** Id of the person who chose the items. */
    owner: string | null;
    onProgress: (finished: number) => void;
    shouldStop: () => boolean;
    /** Id of whoever is signed in; another tab may change that during the run. */
    currentUser: () => string | null;
  },
): Promise<BulkResult<T>[]> {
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
      // The gateway can give up, or the answer can break off, while the server still works
      const answered = status !== undefined && status !== 504 && !NO_SERVER.includes(status);
      results.push({ item, outcome: answered ? "failed" : "unknown", status, error });
      over = status === 401 || (status !== undefined && NO_SERVER.includes(status) && !timedOut);
    }
    onProgress(results.length);
  }
  return results;
}
