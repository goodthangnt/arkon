/**
 * Uploads a list of files one request at a time. It lives outside React so that
 * closing the dialog or opening another page neither stops it nor loses the results.
 */

// Node runs the tests on this file directly and needs the file extension.
// @ts-expect-error -- TypeScript refuses ".ts" in an import, but still reads the types
import { serverMsg } from "./i18n/core.ts";

export type UploadSettings = {
  typeId: string;
  departmentIds: string[];
  keepVerbatim: boolean;
};

export type UploadItem = {
  /** Sent to the server, which creates at most one document per id. */
  id: string;
  file: File;
  status: "queued" | "uploading" | "done" | "failed";
  /** In English; show it with serverText(). */
  error?: string;
};

export type UploadState = {
  items: UploadItem[];
  running: boolean;
  /** Stop was pressed: the current file finishes, the rest stay queued. */
  stopping: boolean;
  settings: UploadSettings | null;
  /** Documents created since the page was loaded. */
  uploadedCount: number;
};

export const ACCEPTED_EXTENSIONS = ["pdf", "docx", "doc", "xlsx", "xls", "csv", "txt", "md", "pptx"];
const ACCEPTED_MIMES = [
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "application/msword",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "application/vnd.ms-excel",
  "text/plain",
  "text/csv",
  "text/markdown",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation",
];

export function getFileExtension(name: string): string {
  return (name.split(".").pop() || "").toLowerCase();
}

/** The reason in English, to be shown with serverText(), or null for a good file. */
export function validateFile(f: File): string | null {
  const ext = getFileExtension(f.name);
  if (!ACCEPTED_EXTENSIONS.includes(ext) && !ACCEPTED_MIMES.includes(f.type)) {
    return serverMsg(`Unsupported file type ".${ext}". Accepted: ${ACCEPTED_EXTENSIONS.join(", ")}`);
  }
  if (f.size > 50 * 1024 * 1024) {
    return serverMsg("File too large. Maximum size is 50 MB.");
  }
  return null;
}

type SendFile = (item: UploadItem, settings: UploadSettings) => Promise<unknown>;

export const EMPTY_STATE: UploadState = {
  items: [], running: false, stopping: false, settings: null, uploadedCount: 0,
};

/** crypto.randomUUID() is missing on plain-http origins, which self-hosted installs use. */
function newUploadId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");
}

const sameFile = (a: File, b: File) =>
  a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;

export function needsKnowledgeType(itemCount: number, typeId: string): boolean {
  return itemCount > 1 && !typeId;
}

/** currentUser returns the id of whoever is signed in, or null. */
export function createUploadQueue(send: SendFile, currentUser: () => string | null) {
  let state = EMPTY_STATE;
  let owner: string | null = null; // who picked these files; another tab may sign in someone else
  let run = 0; // reset() bumps it, so an older loop stops and cannot write any more
  const listeners = new Set<() => void>();

  const set = (patch: Partial<UploadState>) => {
    state = { ...state, ...patch };
    listeners.forEach((listener) => listener());
  };
  const patchItem = (id: string, patch: Partial<UploadItem>) =>
    set({ items: state.items.map((i) => (i.id === id ? { ...i, ...patch } : i)) });
  const warnBeforeUnload = (e: Event) => e.preventDefault();
  const guardUnload = (on: boolean) => {
    if (typeof window === "undefined") return;
    if (on) window.addEventListener("beforeunload", warnBeforeUnload);
    else window.removeEventListener("beforeunload", warnBeforeUnload);
  };

  const reset = () => {
    run += 1;
    owner = null;
    guardUnload(false);
    set({ items: [], running: false, stopping: false, settings: null });
  };

  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    getState: () => state,

    /** Returns the names that were left out because the same file is already listed. */
    add(files: File[]): string[] {
      if (state.running) return [];
      if (state.items.length === 0) owner = currentUser();
      const items = [...state.items];
      const duplicates: string[] = [];
      for (const file of files) {
        if (items.some((i) => sameFile(i.file, file))) duplicates.push(file.name);
        else items.push({ id: newUploadId(), file, status: "queued" });
      }
      set({ items });
      return duplicates;
    },

    remove(id: string) {
      if (state.running) return;
      const items = state.items.filter((i) => i.id !== id);
      if (items.every((i) => i.status === "done")) reset();
      else set({ items });
    },

    /** Ends the batch after the current file. */
    stop() {
      if (state.running) set({ stopping: true });
    },

    reset,

    /**
     * Uploads every file that is not done yet, in order. Resolves to true once all
     * are done, after emptying the list.
     */
    async start(settings: UploadSettings): Promise<boolean> {
      if (state.running || state.items.length === 0) return false;
      if (needsKnowledgeType(state.items.length, settings.typeId)) return false;
      const current = ++run;
      const pending = state.items.filter((i) => i.status !== "done");
      set({
        running: true,
        settings,
        items: state.items.map((i) =>
          i.status === "done" ? i : { ...i, status: "queued", error: undefined }),
      });
      guardUnload(true);

      for (const item of pending) {
        if (state.stopping) break;
        patchItem(item.id, { status: "uploading" });
        try {
          const user = currentUser();
          if (user && user !== owner) {
            throw Object.assign(
              new Error(serverMsg("Another account is signed in. Sign in again as the person who picked these files, or clear the list.")),
              { status: 401 },
            );
          }
          await send(item, settings);
          if (current !== run) return false;
          patchItem(item.id, { status: "done" });
          set({ uploadedCount: state.uploadedCount + 1 });
        } catch (err) {
          if (current !== run) return false;
          const error = err instanceof Error ? err.message : serverMsg("Upload failed");
          patchItem(item.id, { status: "failed", error });
          // Signed out, or not allowed with these settings: every other file would fail too
          const status = (err as { status?: number } | null)?.status;
          if (status === 401 || status === 403) break;
        }
      }

      guardUnload(false);
      const allDone = state.items.every((i) => i.status === "done");
      if (allDone) reset();
      else set({ running: false, stopping: false });
      return allDone;
    },
  };
}
