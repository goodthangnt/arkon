"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { runBulk, type BulkResult } from "@/lib/bulk-run";
import type { SelectedDocument, Selection } from "@/lib/document-selection";
import { currentUser } from "@/lib/document-uploads";
import { useI18n } from "@/lib/i18n/provider";

type Action = "delete" | "retry";
type Results = BulkResult<SelectedDocument>[];

/** A deletion can wait until the compiler has finished with the wiki pages of the department. */
const TIMEOUT_MS = 120_000;
const NAMED = 5;

const send = (action: Action, { id, status }: SelectedDocument) =>
  action === "delete"
    ? api(`/api/sources/${id}?seen_status=${status}`, { method: "DELETE", timeoutMs: TIMEOUT_MS })
    : api(`/api/sources/${id}/retry?failed_only=true`, { method: "POST", timeoutMs: TIMEOUT_MS });

/** What can be done with the ticked documents. */
export function BulkActions({ selection, onClear, onFinished }: {
  selection: Selection;
  onClear: () => void;
  onFinished: (results: Results) => void;
}) {
  const { t } = useI18n();
  // The documents as they were when the dialog opened; later changes of the list do not change them
  const [job, setJob] = useState<{ action: Action; documents: SelectedDocument[] } | null>(null);
  const failed = [...selection.values()].filter((d) => d.status === "error");

  return (
    <>
      {selection.size > 0 && (
        <div
          role="toolbar"
          aria-label={t("Actions for the selected documents")}
          className="sticky top-2 z-20 flex flex-wrap items-center gap-2 rounded-xl border border-primary/40 bg-card px-3 py-2 shadow-sahara"
        >
          <span className="text-sm font-medium tabular-nums mr-auto">{t("{n} selected", { n: selection.size })}</span>
          {failed.length > 0 && (
            <Button variant="outline" size="sm" onClick={() => setJob({ action: "retry", documents: failed })}>
              <span aria-hidden="true" className="material-symbols-outlined text-base">refresh</span>
              {t("Retry ({n} failed)", { n: failed.length })}
            </Button>
          )}
          <Button
            variant="destructive" size="sm"
            onClick={() => setJob({ action: "delete", documents: [...selection.values()] })}
          >
            <span aria-hidden="true" className="material-symbols-outlined text-base">delete</span>
            {t("Delete ({n})", { n: selection.size })}
          </Button>
          <Button variant="ghost" size="sm" onClick={onClear}>{t("Clear selection")}</Button>
        </div>
      )}
      {job && <BulkDialog {...job} onFinished={onFinished} onClose={() => setJob(null)} />}
    </>
  );
}

function BulkDialog({ action, documents, onFinished, onClose }: {
  action: Action;
  documents: SelectedDocument[];
  onFinished: (results: Results) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const [finished, setFinished] = useState<number | null>(null);
  const [stopping, setStopping] = useState(false);
  const [results, setResults] = useState<Results | null>(null);
  const stop = useRef(false);
  const cancel = useRef<HTMLButtonElement>(null);
  const n = documents.length;
  const running = finished !== null && !results;

  // Opening another page of the portal ends the run after the current document
  useEffect(() => () => { stop.current = true; }, []);
  useEffect(() => {
    if (!running) return;
    const warn = (e: Event) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [running]);

  const start = async () => {
    stop.current = false;
    setFinished(0);
    const all = await runBulk(documents, (d) => send(action, d), {
      owner: user?.id ?? null,
      onProgress: setFinished, shouldStop: () => stop.current, currentUser,
    });
    setResults(all);
    onFinished(all);
  };

  let title = action === "delete"
    ? (n === 1 ? t("Delete {n} document?", { n }) : t("Delete {n} documents?", { n }))
    : (n === 1 ? t("Retry {n} failed document?", { n }) : t("Retry {n} failed documents?", { n }));
  if (running) title = action === "delete" ? t("Deleting documents") : t("Retrying documents");
  if (results) title = t("Result");

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !running) onClose(); }}>
      <DialogContent
        showCloseButton={!running}
        initialFocus={cancel}
        className="sm:max-w-lg max-h-[calc(100dvh-2rem)] overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle className="text-xl pr-6">{title}</DialogTitle>
          {finished === null && (
            <DialogDescription>
              {action === "delete"
                ? t("Wiki pages made only from these documents are deleted too. This cannot be undone.")
                : t("The documents are processed again. This can use AI tokens.")}
            </DialogDescription>
          )}
        </DialogHeader>

        {finished === null && (
          <>
            <ul className="flex flex-col gap-1 text-sm">
              {documents.slice(0, NAMED).map((d) => <li key={d.id} className="truncate" title={d.title}>{d.title}</li>)}
              {n > NAMED && <li className="text-muted-foreground">{t("and {n} more", { n: n - NAMED })}</li>}
            </ul>
            <div className="flex flex-wrap justify-end gap-2">
              <Button ref={cancel} variant="outline" onClick={onClose}>{t("Cancel")}</Button>
              <Button variant={action === "delete" ? "destructive" : "default"} onClick={start}>
                {action === "delete"
                  ? (n === 1 ? t("Delete {n} document", { n }) : t("Delete {n} documents", { n }))
                  : (n === 1 ? t("Retry {n} document", { n }) : t("Retry {n} documents", { n }))}
              </Button>
            </div>
          </>
        )}

        {running && (
          <>
            <progress
              className="w-full h-2 appearance-none rounded-full overflow-hidden bg-muted [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary [&::-moz-progress-bar]:bg-primary"
              value={finished} max={n}
              aria-label={t("{done} of {total} finished", { done: finished, total: n })}
            />
            <p className="text-sm tabular-nums">{t("{done} of {total} finished", { done: finished, total: n })}</p>
            <p className="text-xs text-muted-foreground">
              {t("Keep this page open. The rest stays untouched if you leave it.")}
            </p>
            <div className="flex justify-end">
              <Button variant="outline" disabled={stopping} onClick={() => { stop.current = true; setStopping(true); }}>
                {stopping ? t("Stopping...") : t("Stop")}
              </Button>
            </div>
          </>
        )}

        {results && <ResultList action={action} results={results} onClose={onClose} />}
      </DialogContent>
    </Dialog>
  );
}

function ResultList({ action, results, onClose }: { action: Action; results: Results; onClose: () => void }) {
  const { t, serverText } = useI18n();
  const count = (outcome: string) => results.filter((r) => r.outcome === outcome).length;
  const counts = [
    action === "delete" ? t("Deleted: {n}", { n: count("done") }) : t("Queued again: {n}", { n: count("done") }),
    count("failed") && t("Not possible: {n}", { n: count("failed") }),
    count("unknown") && t("Without an answer: {n}", { n: count("unknown") }),
    count("not_started") && t("Not started: {n}", { n: count("not_started") }),
  ].filter(Boolean);
  const problems = results.filter((r) => r.error);

  return (
    <>
      <div role="status" className="text-sm font-medium">{counts.map((text) => <p key={String(text)}>{text}</p>)}</div>
      {problems.length > 0 && (
        <ul className="flex flex-col gap-2 max-h-64 overflow-y-auto rounded-lg border border-border p-3 text-sm">
          {problems.map(({ item, outcome, error }) => (
            <li key={item.id}>
              <p className="font-medium break-words">{item.title}</p>
              <p className="text-xs text-muted-foreground break-words">
                {error && serverText(error)}
                {outcome === "unknown" && ` ${t("Check in the list whether it was done.")}`}
              </p>
            </li>
          ))}
        </ul>
      )}
      <div className="flex justify-end"><Button onClick={onClose}>{t("Done")}</Button></div>
    </>
  );
}
