"use client";

import { useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";
import { useI18n, type I18n } from "@/lib/i18n/provider";
import { ChatMarkdown, SourceNumber } from "./chat-markdown";
import { Icon, IconButton } from "./icon";
import type { ChatMessage, ChatModel, ChatNotice, ChatSource, ChatStep, LiveAnswer } from "./types";

function Note({ icon, bad, children }: { icon: string; bad?: boolean; children: ReactNode }) {
  return (
    <div
      className={cn(
        "mb-3 flex gap-2.5 rounded-lg px-3.5 py-2.5 text-sm leading-normal",
        bad ? "bg-red-50 text-red-600" : "bg-amber-50 text-amber-700",
      )}
    >
      <Icon name={icon} />
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

function TextButton(props: React.ComponentProps<"button">) {
  return (
    <button
      type="button"
      className="rounded font-semibold underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring"
      {...props}
    />
  );
}

function stepText({ t }: I18n, step: ChatStep): string {
  switch (step.kind) {
    case "search": return t("Searching for “{text}”", { text: step.text });
    case "read": return t("Reading “{text}”", { text: step.text });
    case "skill": return step.text ? t("Following the skill “{text}”", { text: step.text }) : t("Looking at the AI skills");
    case "file": return t("Reading the file “{text}”", { text: step.text });
    case "pictures": return t("Reading the images in “{text}”", { text: step.text });
  }
}

function Steps({ steps, running, progress }: { steps: ChatStep[]; running: boolean; progress?: LiveAnswer["progress"] }) {
  const i18n = useI18n();
  const shown = running ? steps.slice(-6) : steps;
  return (
    <ul className="grid gap-1 text-[13px] text-muted-foreground">
      {shown.map((step, i) => {
        const last = running && i === shown.length - 1;
        return (
          <li key={steps.length - shown.length + i} className="flex items-start gap-2">
            <Icon
              name={last ? "progress_activity" : "check"}
              className={cn("mt-0.5 text-base", last && "animate-spin text-primary")}
            />
            <span className="min-w-0 break-words">
              {stepText(i18n, step)}
              {last && progress && ` (${progress.done}/${progress.total})`}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function pageList(pages: number[]): string {
  const shown = pages.slice(0, 12).join(", ");
  return pages.length > 12 ? `${shown}…` : shown;
}

function noticeText({ t }: I18n, notice: ChatNotice, models: ChatModel[]): string {
  const values = { file: notice.file ?? "", pages: pageList(notice.pages ?? []) };
  switch (notice.kind) {
    case "no_images": {
      const able = models.filter((m) => m.images).map((m) => m.name).join(", ");
      return able
        ? t("This model cannot read images, so these pages of “{file}” were left out: {pages}. Models that can: {models}.", { ...values, models: able })
        : t("This model cannot read images, so these pages of “{file}” were left out: {pages}.", values);
    }
    case "unread":
      return t("These pages of “{file}” could not be read yet: {pages}. Ask again to continue with them.", values);
    case "partly":
      return t("Only about {percent}% of “{file}” was read for this answer. Ask about one part to go deeper.", { ...values, percent: notice.percent ?? 0 });
    case "words_only":
      return t("Arkon searched only by words this time. Documents that use other words may be missing.");
    case "incomplete":
      return t("The AI service ended before the answer was complete. Ask again or ask for the rest.");
    case "cut_off":
      return t("The answer reached its maximum length and was cut off. Ask for the rest.");
  }
}

export function sourcePlace({ t }: I18n, source: Pick<ChatSource, "kind" | "label" | "page">): string {
  const kind = { page: t("Wiki page"), source: t("Original document"), file: t("Attached file") }[source.kind];
  return [kind, source.page && t("page {page}", { page: source.page }), source.label].filter(Boolean).join(", ");
}

export function LiveAnswerView({ live }: { live: LiveAnswer }) {
  const { t } = useI18n();
  return (
    <div className="min-w-0">
      <div role="status" className="mb-3">
        {live.steps.length > 0
          ? <Steps steps={live.steps} running={!live.text} progress={live.progress} />
          : !live.text && <Steps steps={[]} running />}
        {!live.steps.length && !live.text && (
          <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
            <Icon name="progress_activity" className="animate-spin text-base text-primary" />
            {t("Thinking…")}
          </p>
        )}
      </div>
      <ChatMarkdown text={live.text} />
    </div>
  );
}

export function AnswerView({
  message, models, activeSource, busy, onSource, onAgain, onRate,
}: {
  message: ChatMessage;
  models: ChatModel[];
  activeSource?: number;
  busy: boolean;
  onSource: (n: number) => void;
  onAgain: () => void;
  onRate: (rating: -1 | 1 | null) => void;
}) {
  const i18n = useI18n();
  const { t, serverText } = i18n;
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(message.text.replace(/\[\^\d+\]/g, ""));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Refused by the browser; the text can still be selected
    }
  }

  if (message.hidden) {
    return (
      <Note icon="visibility_off">
        {t("This answer used something that you may no longer see or that was deleted, so it is not shown any more.")}{" "}
        <TextButton disabled={busy} onClick={onAgain}>{t("Ask again with the current documents")}</TextButton>
      </Note>
    );
  }
  if (message.state === "running") {
    return (
      <div role="status">
        <Steps steps={message.steps.length ? message.steps : []} running />
        <p className="text-[13px] text-muted-foreground">{t("This answer is being written in another window.")}</p>
      </div>
    );
  }

  const done = message.state === "done";
  return (
    <article aria-label={t("Answer")} className="min-w-0">
      {message.steps.length > 0 && (
        <details className="mb-2.5 text-[13px] text-muted-foreground">
          <summary className="w-fit cursor-pointer rounded outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {t("How Arkon found this ({count} steps)", { count: message.steps.length })}
          </summary>
          <div className="pt-1.5"><Steps steps={message.steps} running={false} /></div>
        </details>
      )}
      {done && message.sources.length === 0 && (
        <Note icon="warning">
          <b>{t("This answer names no source.")}</b> {t("It is not based on a document that you can check here.")}
        </Note>
      )}
      <ChatMarkdown text={message.text} activeSource={activeSource} onSource={onSource} />
      {message.state === "stopped" && (
        <Note icon="stop_circle">
          {t("You stopped this answer.")} <TextButton disabled={busy} onClick={onAgain}>{t("Answer again")}</TextButton>
        </Note>
      )}
      {message.state === "failed" && (
        <Note icon="error" bad>
          {serverText(message.error) || t("The answer failed.")}{" "}
          <TextButton disabled={busy} onClick={onAgain}>{t("Try again")}</TextButton>
        </Note>
      )}
      {message.notices.map((notice, i) => (
        <Note key={i} icon="info">{noticeText(i18n, notice, models)}</Note>
      ))}
      {message.sources.length > 0 && (
        <section className="grid gap-1 border-t border-border pt-2.5">
          <h2 className="font-sans text-[13px]">{t("Sources")}</h2>
          {message.sources.map((source) => (
            <button
              key={source.n}
              type="button"
              aria-expanded={activeSource === source.n}
              className={cn(
                "flex w-full items-baseline gap-2 rounded-md px-2 py-1.5 text-left text-[13px] outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring",
                activeSource === source.n && "bg-accent",
              )}
              onClick={() => onSource(source.n)}
            >
              <SourceNumber n={source.n} active={activeSource === source.n} />
              <span className="min-w-0 break-words">
                {source.title}
                <small className="block text-xs text-muted-foreground">{sourcePlace(i18n, source)}</small>
              </span>
            </button>
          ))}
        </section>
      )}
      {message.text && (
        <div className="mt-1.5 flex flex-wrap items-center gap-0.5 text-[13px] text-muted-foreground">
          <IconButton icon={copied ? "check" : "content_copy"} label={t("Copy the answer")} onClick={() => void copy()} />
          {done && (
            <>
              <IconButton
                icon="thumb_up" label={t("The answer is right")} aria-pressed={message.rating === 1} active={message.rating === 1}
                onClick={() => onRate(message.rating === 1 ? null : 1)}
              />
              <IconButton
                icon="thumb_down" label={t("The answer is wrong")} aria-pressed={message.rating === -1} active={message.rating === -1}
                onClick={() => onRate(message.rating === -1 ? null : -1)}
              />
            </>
          )}
          <span className="ml-1.5 text-xs">
            {message.model_name} ({message.in_house ? t("Internal||model") : t("Public||model")})
            {message.style_name && ` · ${message.style_name}`}
          </span>
          {message.rating && <span className="ml-1.5 text-xs">{t("Thank you. Administrators see only the number of ratings.")}</span>}
        </div>
      )}
    </article>
  );
}
