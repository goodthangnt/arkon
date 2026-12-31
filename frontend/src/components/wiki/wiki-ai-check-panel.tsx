"use client";

import React from "react";
import { msg, type Message } from "@/lib/i18n/dictionary";
import { useI18n, type I18n } from "@/lib/i18n/provider";
import { AiCheckItem, AiCheckResults, AiCheckStatus } from "@/types/wiki";

type Props = {
  status: AiCheckStatus | string;
  results: AiCheckResults | null;
};

const BADGE_STATUSES = ["passed", "warned", "failed", "running", "queued", "skipped"];

function statusBadge(status: AiCheckStatus | string) {
  switch (status) {
    case "passed":
      return { classes: "bg-emerald-100 dark:bg-emerald-900/40 text-emerald-700 dark:text-emerald-200", icon: "check_circle" };
    case "warned":
      return { classes: "bg-amber-100 dark:bg-amber-900/40 text-amber-700 dark:text-amber-200", icon: "warning" };
    case "failed":
      return { classes: "bg-rose-100 dark:bg-rose-900/40 text-rose-700 dark:text-rose-200", icon: "report" };
    case "running":
      return { classes: "bg-blue-100 dark:bg-blue-900/40 text-blue-700 dark:text-blue-200", icon: "progress_activity" };
    case "queued":
      return { classes: "bg-blue-100 dark:bg-blue-900/40 text-blue-700 dark:text-blue-200", icon: "schedule" };
    case "skipped":
      return { classes: "bg-muted text-muted-foreground", icon: "skip_next" };
    case "pending":
    default:
      return { classes: "bg-muted text-muted-foreground", icon: "schedule" };
  }
}

function checkIcon(check: AiCheckItem): { icon: string; cls: string } {
  switch (check.status) {
    case "pass":
      return { icon: "check_circle", cls: "text-emerald-600 dark:text-emerald-400" };
    case "warn":
      return { icon: "warning", cls: "text-amber-600 dark:text-amber-400" };
    case "fail":
      return { icon: "cancel", cls: "text-rose-600 dark:text-rose-400" };
    case "skipped":
    default:
      return { icon: "remove_circle", cls: "text-muted-foreground" };
  }
}

function formatMatch(m: AiCheckItem["matches"][number]): string {
  if (typeof m === "string") return m;
  if (m.slug && typeof m.score === "number") {
    return `${m.slug} (${(m.score * 100).toFixed(0)}%)`;
  }
  if (m.slug) return m.slug;
  if (m.snippet) return m.line ? `L${m.line}: ${m.snippet}` : m.snippet;
  return JSON.stringify(m);
}

// Human-friendly labels for each check id. The fallback (last entry) covers
// any new check id added on the backend that doesn't yet have a label.
const CHECK_LABELS: Record<string, { label: Message; category: Message }> = {
  "pii.email": { label: msg("Email addresses"), category: msg("Sensitive data") },
  "pii.phone_vn": { label: msg("Phone numbers"), category: msg("Sensitive data") },
  "pii.cccd_vn": { label: msg("National ID numbers"), category: msg("Sensitive data") },
  "secret.api_key_sk": { label: msg("Generic API key (sk-…)"), category: msg("Sensitive data") },
  "secret.anthropic": { label: msg("Anthropic API key"), category: msg("Sensitive data") },
  "secret.aws_access": { label: msg("AWS access key"), category: msg("Sensitive data") },
  "secret.github_pat": { label: msg("GitHub personal access token"), category: msg("Sensitive data") },
  "secret.google_api": { label: msg("Google API key"), category: msg("Sensitive data") },
  "secret.jwt": { label: msg("JWT token"), category: msg("Sensitive data") },
  "secret.private_key": { label: msg("Private key block"), category: msg("Sensitive data") },
  "links.broken": { label: msg("Broken wikilinks"), category: msg("Structure") },
  "links.self": { label: msg("Self-referencing link"), category: msg("Structure") },
  "length.sanity": { label: msg("Content length"), category: msg("Structure") },
  "markdown.heading_jump": { label: msg("Heading hierarchy"), category: msg("Structure") },
  "markdown.unclosed_fence": { label: msg("Unclosed code fence"), category: msg("Structure") },
  "semantic.duplicate": { label: msg("Similar existing pages"), category: msg("Duplicates") },
  "llm.tone": { label: msg("Writing tone"), category: msg("AI judgment") },
  "llm.scope_fit": { label: msg("Topic fit"), category: msg("AI judgment") },
  "llm.factual": { label: msg("Factual concerns"), category: msg("AI judgment") },
  "runner.error": { label: msg("AI runner error"), category: msg("System") },
};

function describeCheck(id: string, t: I18n["t"]): { label: string; category: string } {
  const known = CHECK_LABELS[id];
  if (known) return { label: t(known.label), category: t(known.category) };
  // Fallback for unknown ids: prettify "foo.bar_baz" -> "Foo · Bar baz".
  const [cat, rest] = id.split(".");
  const pretty = (rest || cat).replace(/_/g, " ").replace(/\b\w/g, (m) => m.toUpperCase());
  return { label: pretty, category: cat.replace(/_/g, " ") };
}

export function WikiAiCheckPanel({ status, results }: Props) {
  const { t, label, serverText } = useI18n();
  const [expanded, setExpanded] = React.useState(false);
  const badge = statusBadge(status);
  const summary = results?.summary;
  const allChecks = results?.checks || [];
  const flagged = allChecks.filter((c) => c.status === "warn" || c.status === "fail");
  const passed = allChecks.filter((c) => c.status === "pass");
  const skipped = allChecks.filter((c) => c.status === "skipped");
  const counts = { pass: passed.length, skipped: skipped.length };
  const [showPassed, setShowPassed] = React.useState(false);

  return (
    <div className="border-t border-border bg-muted/30">
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        className="w-full flex items-center gap-2 px-4 py-2 text-xs hover:bg-muted/50 transition-colors"
      >
        <span
          className={`material-symbols-outlined ${
            status === "running" || status === "queued" ? "animate-spin" : ""
          }`}
          style={{ fontSize: 16 }}
        >
          {badge.icon}
        </span>
        <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wide ${badge.classes}`}>
          {t("AI: {status}", {
            status: label("aiCheckStatus", BADGE_STATUSES.includes(status) ? status : "pending"),
          })}
        </span>
        {summary && (
          <span className="text-muted-foreground tabular-nums">
            {summary.skipped > 0
              ? t("{pass} pass · {warn} warn · {fail} fail · {skipped} skipped", summary)
              : t("{pass} pass · {warn} warn · {fail} fail", summary)}
          </span>
        )}
        <span className="ml-auto material-symbols-outlined text-muted-foreground" style={{ fontSize: 16 }}>
          {expanded ? "expand_less" : "expand_more"}
        </span>
      </button>

      {expanded && (
        <div className="px-4 pb-3 space-y-3">
          {!results ? (
            <p className="text-xs text-muted-foreground italic">
              {status === "running"
                ? t("AI pre-review in progress.")
                : status === "queued"
                  ? t("AI pre-review queued — worker will pick it up shortly.")
                  : t("AI pre-review has not run yet.")}
            </p>
          ) : (
            <>
              {/* Flagged checks first — these need attention */}
              {flagged.length === 0 ? (
                <p className="text-xs text-emerald-700 dark:text-emerald-300">
                  {t("All checks passed.")}
                </p>
              ) : (
                <ul className="space-y-1.5">
                  {flagged.map((c) => {
                    const ico = checkIcon(c);
                    const desc = describeCheck(c.id, t);
                    return (
                      <li key={c.id} className="flex gap-2 text-xs">
                        <span
                          className={`material-symbols-outlined shrink-0 mt-0.5 ${ico.cls}`}
                          style={{ fontSize: 14 }}
                        >
                          {ico.icon}
                        </span>
                        <div className="flex-1 min-w-0">
                          <p className="flex flex-wrap items-baseline gap-x-1.5" title={c.id}>
                            <span className="font-medium">{desc.label}</span>
                            <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                              {desc.category}
                            </span>
                          </p>
                          {c.message && <p>{serverText(c.message)}</p>}
                          {c.matches.length > 0 && (
                            <ul className="mt-0.5 ml-2 text-muted-foreground text-[11px] list-disc list-inside">
                              {c.matches.slice(0, 5).map((m, i) => (
                                <li key={i} className="truncate">{formatMatch(m)}</li>
                              ))}
                              {c.matches.length > 5 && (
                                <li className="italic">{t("+{n} more…", { n: c.matches.length - 5 })}</li>
                              )}
                            </ul>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}

              {/* Passed + skipped checks — collapsed by default. Reviewers
                  can expand to see what the AI already verified. */}
              {(passed.length > 0 || skipped.length > 0) && (
                <div>
                  <button
                    type="button"
                    onClick={() => setShowPassed((s) => !s)}
                    className="text-[11px] text-muted-foreground hover:text-foreground flex items-center gap-1"
                  >
                    <span
                      className="material-symbols-outlined"
                      style={{ fontSize: 14 }}
                    >
                      {showPassed ? "expand_less" : "expand_more"}
                    </span>
                    {skipped.length > 0
                      ? showPassed
                        ? t("Hide {pass} pass · {skipped} skipped", counts)
                        : t("Show {pass} pass · {skipped} skipped", counts)
                      : showPassed
                        ? t("Hide {pass} pass", counts)
                        : t("Show {pass} pass", counts)}
                  </button>
                  {showPassed && (
                    <ul className="mt-1.5 space-y-1 pl-1">
                      {[...passed, ...skipped].map((c) => {
                        const ico = checkIcon(c);
                        const desc = describeCheck(c.id, t);
                        return (
                          <li
                            key={c.id}
                            className="flex gap-2 text-[11px] text-muted-foreground"
                            title={c.id}
                          >
                            <span
                              className={`material-symbols-outlined shrink-0 mt-0.5 ${ico.cls}`}
                              style={{ fontSize: 12 }}
                            >
                              {ico.icon}
                            </span>
                            <div className="flex-1 min-w-0">
                              <span>{desc.label}</span>
                              <span className="ml-1.5 text-muted-foreground/70 text-[10px] uppercase tracking-wide">
                                {desc.category}
                              </span>
                              {c.message && (
                                <span className="ml-1 italic">— {serverText(c.message)}</span>
                              )}
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              )}
            </>
          )}
          <p className="text-[10px] text-muted-foreground italic pt-1">
            {t("AI checks are advisory — they do not block approval.")}
          </p>
        </div>
      )}
    </div>
  );
}
