"use client";

import { useRef, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";
import { Icon, IconButton } from "./icon";
import type { ChatFile, ChatModel, ChatStyle } from "./types";

const FILE_TYPES = ".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.webp"; // i18n-ignore: file types
const MAX_CHARS = 4_000;

/** A file while it is sent to the server. */
export type Upload = { key: string; name: string };

export function FileChip({
  file, onRemove, onOpen,
}: { file: Pick<ChatFile, "name" | "state" | "error">; onRemove?: () => void; onOpen?: () => void }) {
  const { t, serverText } = useI18n();
  const failed = file.state === "failed";
  return (
    <span
      className={cn(
        "inline-flex max-w-full items-center gap-1.5 rounded-md py-1 pl-2.5 text-[13px]",
        onRemove ? "pr-1" : "pr-2.5",
        failed ? "bg-red-50 text-red-600" : "bg-accent text-accent-foreground",
      )}
    >
      <Icon
        name={failed ? "error" : file.state === "reading" ? "progress_activity" : "description"}
        className={cn("text-base", file.state === "reading" && "animate-spin")}
      />
      {onOpen ? (
        <button type="button" title={t("Save the file")} className="min-w-0 truncate underline-offset-2 hover:underline" onClick={onOpen}>
          {file.name}
        </button>
      ) : <span className="min-w-0 truncate">{file.name}</span>}
      {file.state === "reading" && <span className="shrink-0 text-xs">{t("Being read…")}</span>}
      {failed && <span className="min-w-0 text-xs">{serverText(file.error)}</span>}
      {onRemove && (
        <button
          type="button" aria-label={t("Remove the file {name}", { name: file.name })}
          className="grid size-6 shrink-0 place-items-center rounded hover:bg-card max-md:size-8" onClick={onRemove}
        >
          <Icon name="close" className="text-base" />
        </button>
      )}
    </span>
  );
}

export function Composer({
  input, text, onText, models, model, onModel, styles, style, onStyle, asked, canKeep, onAsked, files, uploads, fileCount, running, blocked, wide, first, error,
  onAttach, onRemove, onSend, onStop,
}: {
  input: RefObject<HTMLTextAreaElement | null>;
  text: string;
  onText: (text: string) => void;
  models: ChatModel[];
  model: ChatModel;
  onModel: (model: ChatModel) => void;
  /** Ways of answering that the organization wrote. Null is the general one. */
  styles: ChatStyle[];
  style: string | null;
  onStyle: (id: string | null) => void;
  /** A public model that waits for the agreement of the person, because the conversation has files. */
  asked: ChatModel | null;
  /** There is an internal model to stay with. */
  canKeep: boolean;
  onAsked: (agreed: boolean) => void;
  files: ChatFile[];
  uploads: Upload[];
  fileCount: number;
  running: boolean;
  blocked: boolean;
  wide: boolean;
  first: boolean;
  error: string;
  onAttach: (files: File[]) => void;
  onRemove: (file: ChatFile) => void;
  onSend: () => void;
  onStop: () => void;
}) {
  const { t } = useI18n();
  const picker = useRef<HTMLInputElement>(null);
  const hasFiles = files.length + uploads.length > 0;

  return (
    <form
      className="px-3 pb-3 md:px-5 md:pb-3.5"
      onSubmit={(e) => {
        e.preventDefault();
        onSend();
      }}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (e.dataTransfer.files.length) onAttach([...e.dataTransfer.files]);
      }}
    >
      <div className={cn("mx-auto", wide ? "max-w-[1000px]" : "max-w-[720px]")}>
        {error && <p role="alert" className="mb-2 rounded-lg bg-red-50 px-3.5 py-2 text-sm text-red-600">{error}</p>}
        {asked && (
          <div role="alertdialog" aria-labelledby="chat-public-title" className="mb-2 grid gap-2 rounded-lg border border-border bg-card p-3 text-[13px]">
            <b id="chat-public-title">{t("Switch to {model}?", { model: asked.name })}</b>
            {t("From now on the whole conversation and its {count} attached files are sent outside the company.", { count: fileCount })}
            <div className="flex flex-wrap gap-2">
              <Button variant="destructive" onClick={() => onAsked(true)}>{t("Switch to public")}</Button>
              {canKeep && <Button variant="outline" autoFocus onClick={() => onAsked(false)}>{t("Keep the internal model")}</Button>}
            </div>
          </div>
        )}
        <div className="flex flex-col gap-1.5 rounded-xl border border-input bg-card p-2 focus-within:border-primary focus-within:ring-1 focus-within:ring-primary">
          {hasFiles && (
            <div className="flex flex-wrap gap-1.5">
              {files.map((file) => <FileChip key={file.id} file={file} onRemove={() => onRemove(file)} />)}
              {uploads.map((file) => <FileChip key={file.key} file={{ name: file.name, state: "reading", error: null }} />)}
            </div>
          )}
          <textarea
            ref={input}
            rows={1}
            value={text}
            maxLength={MAX_CHARS}
            aria-label={t("Question")}
            placeholder={hasFiles
              ? t("What should be done with this file?")
              : first ? t("Type a question or attach a file") : t("Ask a follow-up question")}
            className="field-sizing-content max-h-36 min-h-9 w-full resize-none bg-transparent p-1.5 text-[15px] outline-none max-md:text-base"
            onChange={(e) => onText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                onSend();
              }
            }}
            onPaste={(e) => {
              const pasted = [...e.clipboardData.files];
              if (pasted.length) {
                e.preventDefault();
                onAttach(pasted);
              }
            }}
          />
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={picker} type="file" multiple hidden accept={FILE_TYPES}
              onChange={(e) => {
                onAttach([...(e.target.files ?? [])]);
                e.target.value = "";
              }}
            />
            <IconButton
              icon="attach_file" label={t("Attach PDF, Word, Excel or an image, up to 20 MB")}
              onClick={() => picker.current?.click()}
            />
            {styles.length > 0 && (
              <select
                aria-label={t("Choose the answer style")}
                title={t("Choose the answer style")}
                value={style ?? ""}
                className="min-w-0 max-w-[210px] truncate rounded-md border border-border bg-card px-2 py-1.5 text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onChange={(e) => onStyle(e.target.value || null)}
              >
                <option value="">{t("General answer")}</option>
                {styles.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            )}
            <select
              aria-label={t("Choose the AI model")}
              value={model.model_id}
              className="min-w-0 max-w-[210px] truncate rounded-md border border-border bg-card px-2 py-1.5 text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring"
              onChange={(e) => {
                const next = models.find((m) => m.model_id === e.target.value);
                if (next) onModel(next);
              }}
            >
              {models.map((m) => (
                <option key={m.model_id} value={m.model_id}>
                  {m.name} ({m.in_house ? t("Internal||model") : t("Public||model")})
                </option>
              ))}
            </select>
            <span
              className={cn(
                "shrink-0 rounded px-2 py-0.5 text-xs font-bold",
                model.in_house ? "bg-green-100 text-green-700" : "bg-amber-50 text-amber-700",
              )}
            >
              {model.in_house ? t("Internal||model") : t("Public||model")}
            </span>
            <span className="flex-1" />
            {running ? (
              <Button type="button" size="icon-lg" aria-label={t("Stop the answer")} title={t("Stop the answer")} onClick={onStop}>
                <Icon name="stop" />
              </Button>
            ) : (
              <Button type="submit" size="icon-lg" aria-label={t("Send the question")} title={t("Send the question")} disabled={blocked || !text.trim()}>
                <Icon name="arrow_upward" />
              </Button>
            )}
          </div>
        </div>
        <p className={cn("mt-1.5 text-xs", model.in_house ? "text-muted-foreground" : "text-amber-700")}>
          {model.in_house
            ? t("Questions and files are processed only on the company’s own servers.")
            : t("Questions and attached files are sent outside the company. Do not use it for contracts or personnel files.")}{" "}
          {t("AI can be wrong. Open the sources to check.")}
        </p>
      </div>
    </form>
  );
}
