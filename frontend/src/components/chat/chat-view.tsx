"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, apiDownload, ApiError, apiStream, apiUpload } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useI18n } from "@/lib/i18n/provider";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { AnswerView, LiveAnswerView } from "./answer";
import { Composer, FileChip, type Upload } from "./composer";
import { ConversationList } from "./conversation-list";
import { IconButton } from "./icon";
import { SourcePanel } from "./source-panel";
import type {
  ChatChoices, ChatFile, ChatMessage, ChatModel, ChatStep, Conversation, ConversationEntry, LiveAnswer, OpenSource,
} from "./types";

const HISTORY_KEY = "chat-history-hidden";
const POLL_MS = 1_500;
const MAX_BYTES = 20 * 1024 * 1024;

const EMPTY: Conversation = { id: "", title: "", messages: [], files: [] };

const NO_CHOICES: ChatChoices = { styles: [], style_id: null, model_id: null };

const reason = (e: unknown, other: string) => (e instanceof Error && e.message ? e.message : other);

function useHiddenHistory() {
  const [hidden, setHidden] = useState(() => {
    try {
      return localStorage.getItem(HISTORY_KEY) === "1";
    } catch {
      return false;
    }
  });
  const change = (next: boolean) => {
    setHidden(next);
    try {
      localStorage.setItem(HISTORY_KEY, next ? "1" : "0");
    } catch {
      // Only this visit then
    }
  };
  return [hidden, change] as const;
}

/** Four pages that this person may read, as a start. */
function useSuggestions(wanted: boolean) {
  const [titles, setTitles] = useState<string[]>([]);
  useEffect(() => {
    if (!wanted) return;
    let stale = false;
    async function load() {
      try {
        const pages = await api<{ title: string }[]>("/api/wiki/pages?limit=4&page_type=concept");
        if (!stale) setTitles(pages.map((p) => p.title));
      } catch {
        // The page works without them
      }
    }
    void load();
    return () => {
      stale = true;
    };
  }, [wanted]);
  return titles;
}

export function ChatView({ id, onOpen }: { id: string | null; onOpen: (id: string | null, replace?: boolean) => void }) {
  const { t } = useI18n();
  const { isAdmin } = useAuth();
  const [models, setModels] = useState<ChatModel[] | null>(null);
  const [modelId, setModelId] = useState<string | null>(null);
  const [choices, setChoices] = useState(NO_CHOICES);
  // Undefined until the person or an earlier answer decides; null is the general style
  const [styleId, setStyleId] = useState<string | null | undefined>();
  const [asked, setAsked] = useState<ChatModel | null>(null);
  const [agreed, setAgreed] = useState("");
  const [entries, setEntries] = useState<ConversationEntry[] | null>(null);
  const [more, setMore] = useState(false);
  const [loaded, setLoaded] = useState<Conversation>(EMPTY);
  const [failed, setFailed] = useState<string | null>(null);
  const [live, setLive] = useState<LiveAnswer | null>(null);
  const [uploads, setUploads] = useState<(Upload & { conversationId: string })[]>([]);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [source, setSource] = useState<OpenSource | null>(null);
  const [hidden, setHidden] = useHiddenHistory();
  const [drawer, setDrawer] = useState(false);

  const input = useRef<HTMLTextAreaElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  const stream = useRef<AbortController | null>(null);
  const creating = useRef<Promise<string> | null>(null);
  const sending = useRef(false);
  // Counts changes of files on this page, so that an older answer of the server does not undo one
  const changes = useRef(0);
  const shownId = useRef(id);

  const conversation = loaded.id === (id ?? "") ? loaded : null;
  const fresh = id === null || (conversation !== null && conversation.messages.length === 0 && live?.conversationId !== id);
  const liveHere = live && live.conversationId === id ? live : null;
  const chosen = models?.find((m) => m.model_id === modelId) ?? null;
  const model = chosen ?? models?.find((m) => m.model_id === choices.model_id) ?? models?.[0] ?? null;
  const style = choices.styles.find((s) => s.id === (styleId === undefined ? choices.style_id : styleId))?.id ?? null;
  const unsent = conversation?.files.filter((f) => f.message_id === null && !liveHere?.files.some((l) => l.id === f.id)) ?? [];
  const uploading = uploads.filter((u) => u.conversationId === (id ?? ""));
  const fileCount = (conversation?.files.length ?? 0) + uploading.length;
  // Files go to a public model only after the person agreed: also when the model of this
  // conversation is no longer offered, or the administrator took its internal label away
  const consent = (m: ChatModel) => `${id} ${m.model_id}`;
  const lastAnswer = conversation?.messages.findLast((m) => m.role === "assistant");
  const unconfirmed = model && !model.in_house && fileCount > 0 && (!chosen || lastAnswer?.in_house) && agreed !== consent(model) ? model : null;
  const toConfirm = asked ?? unconfirmed;
  const internal = models?.find((m) => m.in_house) ?? null;
  const suggestions = useSuggestions(fresh);
  const wide = hidden;

  const loadEntries = useCallback(async (offset = 0) => {
    try {
      const found = await api<{ conversations: ConversationEntry[]; more: boolean }>(`/api/chat/conversations?offset=${offset}`);
      setEntries((old) => {
        const before = offset ? (old ?? []).slice(0, offset) : [];
        const known = new Set(before.map((e) => e.id));
        return [...before, ...found.conversations.filter((e) => !known.has(e.id))];
      });
      setMore(found.more);
    } catch (e) {
      setError(reason(e, t("Action failed")));
    }
  }, [t]);

  /** Shows the stored state, unless another conversation was opened in the meantime. */
  const load = useCallback(async (wanted: string, withModel = false, withAnswer = false) => {
    // What the page still holds of a conversation in the background is old by now
    const forget = () => setLoaded((old) => (old.id === wanted ? EMPTY : old));
    try {
      let found: Conversation;
      let before: number;
      do {
        before = changes.current;
        found = await api<Conversation>(`/api/chat/conversations/${wanted}`);
      } while (before !== changes.current);
      if (shownId.current !== wanted) return forget();
      setLoaded(found);
      setFailed(null);
      const last = found.messages.findLast((m) => m.role === "assistant");
      if (withModel) {
        setModelId(last?.model_id ?? null);
        setStyleId(last ? last.style_id : undefined);
      }
    } catch (e) {
      if (shownId.current !== wanted) return forget();
      setError(reason(e, t("Action failed")));
      setFailed(wanted);
      if (withAnswer) forget();
      if (e instanceof ApiError && e.status === 404) onOpen(null, true);
    }
  }, [onOpen, t]);

  useEffect(() => {
    async function start() {
      void loadEntries();
      try {
        // Together, so that nobody asks before the style of the department is there
        const [offered, mine] = await Promise.all([
          api<ChatModel[]>("/api/chat/models"), api<ChatChoices>("/api/chat/choices"),
        ]);
        setChoices(mine);
        setModels(offered);
      } catch (e) {
        setError(reason(e, t("Action failed")));
      }
    }
    void start();
  }, [loadEntries, t]);

  // Leaving the page ends the answer, as closing the tab does
  useEffect(() => () => stream.current?.abort("left"), []);

  const isLoaded = loaded.id === (id ?? "");
  useEffect(() => {
    shownId.current = id;
    async function show() {
      if (id && !isLoaded) await load(id, true);
    }
    void show();
  }, [id, isLoaded, load]);

  // A file that is read, or an answer in another window
  const waiting = Boolean(conversation?.files.some((f) => f.state === "reading")
    || (!liveHere && conversation?.messages.some((m) => m.state === "running")));
  useEffect(() => {
    if (!waiting || !id) return;
    const timer = setInterval(() => void load(id), POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, id, load]);

  useEffect(() => {
    const box = scroller.current;
    if (box && atEnd.current) box.scrollTop = box.scrollHeight;
  }, [liveHere, conversation]);

  useEffect(() => {
    const close = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setSource(null);
      setDrawer(false);
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, []);

  function open(next: string | null) {
    setDrawer(false);
    setSource(null);
    setAsked(null);
    setError("");
    atEnd.current = true;
    if (next === null) {
      setLoaded(EMPTY);
      setModelId(null);
      setStyleId(undefined);
      input.current?.focus({ preventScroll: true });
    }
    if (next !== id) onOpen(next);
  }

  /** The id of the open conversation. A new one is stored with its first question or file. */
  async function ensure(): Promise<string> {
    if (id) return id;
    if (model) setModelId(model.model_id);
    setStyleId(style);
    creating.current ??= (async () => {
      const made = await api<{ id: string }>("/api/chat/conversations", { method: "POST", body: {} });
      if (shownId.current !== null) return made.id; // another one was opened in the meantime
      shownId.current = made.id;
      setLoaded({ ...EMPTY, id: made.id });
      onOpen(made.id, true);
      return made.id;
    })();
    try {
      return await creating.current;
    } finally {
      creating.current = null;
    }
  }

  async function attach(files: File[]) {
    if (!files.length) return;
    setError("");
    let target: string;
    try {
      target = await ensure();
    } catch (e) {
      setError(reason(e, t("Upload failed")));
      return;
    }
    input.current?.focus({ preventScroll: true });
    const waitingFiles = files.map((file) => ({ key: crypto.randomUUID?.() ?? `${file.name}-${Math.random()}`, name: file.name, conversationId: target, file }));
    setUploads((old) => [...old, ...waitingFiles]);
    for (const { key, file } of waitingFiles) {
      try {
        if (file.size > MAX_BYTES) throw new Error(t("“{name}” is larger than 20 MB.", { name: file.name }));
        const form = new FormData();
        form.append("file", file);
        const stored = await apiUpload<ChatFile>(`/api/chat/conversations/${target}/files`, form);
        changes.current += 1;
        setLoaded((old) => (old.id === target ? { ...old, files: [...old.files.filter((f) => f.id !== stored.id), stored] } : old));
      } catch (e) {
        if (shownId.current === target) setError(`${file.name}: ${reason(e, t("Upload failed"))}`);
      } finally {
        setUploads((old) => old.filter((u) => u.key !== key));
      }
    }
  }

  async function removeFile(file: ChatFile) {
    try {
      await api(`/api/chat/files/${file.id}`, { method: "DELETE" });
      changes.current += 1;
      setLoaded((old) => ({ ...old, files: old.files.filter((f) => f.id !== file.id) }));
      setError("");
    } catch (e) {
      setError(reason(e, t("Delete failed")));
    }
  }

  async function ask(question: string) {
    const wanted = question.trim();
    if (!wanted || !model || live || toConfirm || sending.current) return;
    sending.current = true;
    try {
      await send(wanted, model);
    } finally {
      sending.current = false;
    }
  }

  async function send(wanted: string, model: ChatModel) {
    setError("");
    setSource(null);
    atEnd.current = true;
    const sent = unsent;
    let target: string;
    try {
      target = await ensure();
    } catch (e) {
      setError(reason(e, t("Action failed")));
      return;
    }
    const controller = new AbortController();
    stream.current = controller;
    setLive({ conversationId: target, messageId: null, question: wanted, files: sent, steps: [], progress: null, text: "" });
    const change = (next: (old: LiveAnswer) => LiveAnswer) => setLive((old) => old && next(old));
    let started = false;
    try {
      const events = apiStream(`/api/chat/conversations/${target}/messages`, {
        text: wanted, model_id: model.model_id, in_house: model.in_house, file_ids: sent.map((f) => f.id),
        style_id: style, public_ok: agreed === `${target} ${model.model_id}`,
      }, controller.signal);
      for await (const { event, data } of events) {
        if (event === "start") {
          started = true;
          setText((old) => (old.trim() === wanted ? "" : old));
          change((old) => ({ ...old, messageId: (data as { message_id: string }).message_id }));
        } else if (event === "step") change((old) => ({ ...old, steps: [...old.steps, data as ChatStep], progress: null }));
        else if (event === "progress") change((old) => ({ ...old, progress: data as LiveAnswer["progress"] }));
        else if (event === "text") change((old) => ({ ...old, text: old.text + (data as { delta: string }).delta }));
        else if (event === "reset") change((old) => ({ ...old, text: "" }));
      }
    } catch (e) {
      // A lost connection also ends the answer on the server, which keeps what was written
      if (!started && !controller.signal.aborted && shownId.current === target) setError(reason(e, t("Action failed")));
    }
    if (controller.signal.reason === "left") return;
    if (started || controller.signal.aborted) {
      await load(target, false, true);
      void loadEntries();
    }
    setLive(null);
    stream.current = null;
  }

  async function stop() {
    if (!live) return;
    if (!live.messageId) return stream.current?.abort("stopped");
    try {
      await api(`/api/chat/messages/${live.messageId}/stop`, { method: "POST" });
    } catch (e) {
      setError(reason(e, t("Action failed")));
    }
  }

  async function rate(message: ChatMessage, rating: ChatMessage["rating"]) {
    const show = (value: ChatMessage["rating"]) =>
      setLoaded((old) => ({ ...old, messages: old.messages.map((m) => (m.id === message.id ? { ...m, rating: value } : m)) }));
    show(rating);
    try {
      await api(`/api/chat/messages/${message.id}/rating`, { method: "PUT", body: { rating } });
    } catch (e) {
      show(message.rating);
      setError(reason(e, t("Save failed")));
    }
  }

  async function removeConversation(gone: string) {
    try {
      await api(`/api/chat/conversations/${gone}`, { method: "DELETE" });
      setEntries((old) => old?.filter((e) => e.id !== gone) ?? null);
      if (gone === id) open(null);
    } catch (e) {
      setError(reason(e, t("Delete failed")));
    }
  }

  function chooseModel(next: ChatModel) {
    if (fileCount > 0 && model?.in_house && !next.in_house) setAsked(next);
    else {
      setAsked(null);
      setModelId(next.model_id);
    }
  }

  const list = (
    <ConversationList
      entries={entries} more={more} current={id}
      onOpen={open} onNew={() => open(null)} onDelete={removeConversation}
      onHide={() => {
        setHidden(true);
        setDrawer(false);
      }}
      onMore={() => void loadEntries(entries?.length ?? 0)}
    />
  );
  const showList = () => {
    if (window.matchMedia("(min-width: 1280px)").matches) setHidden(false);
    else setDrawer(true);
  };
  const messages = conversation?.messages ?? [];
  const liveAt = messages.findIndex((m) => m.id === liveHere?.messageId);
  // The server has stored the question of the live answer already
  const shownMessages = liveHere?.messageId
    ? messages.slice(0, liveAt < 0 ? messages.length : liveAt - 1)
    : messages;
  const filesOf = (message: ChatMessage) => conversation?.files.filter((f) => f.message_id === message.id) ?? [];
  const width = wide ? "max-w-[1000px]" : "max-w-[720px]";

  return (
    <div className="relative flex min-h-0 w-full min-w-0">
      {!hidden && (
        <aside aria-label={t("Chat history")} className="hidden w-60 shrink-0 flex-col gap-0.5 overflow-y-auto border-r border-border bg-card p-2.5 xl:flex">
          {list}
        </aside>
      )}
      {drawer && (
        <div className="xl:hidden">
          <div aria-hidden className="absolute inset-0 z-20 bg-foreground/40" onClick={() => setDrawer(false)} />
          <aside aria-label={t("Chat history")} className="absolute inset-y-0 left-0 z-30 flex w-[min(300px,86%)] flex-col gap-0.5 overflow-y-auto bg-card p-2.5 shadow-xl">
            {list}
          </aside>
        </div>
      )}

      <section aria-label={t("Chat")} className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className={cn("flex items-center gap-1 border-b border-border bg-card px-2 py-1.5", !hidden && "xl:hidden")}>
          <IconButton icon="left_panel_open" label={t("Show the chat history")} onClick={showList} />
          <p className="min-w-0 flex-1 truncate font-heading text-sm font-semibold">
            {fresh ? t("Ask||menu") : conversation?.title || liveHere?.question}
          </p>
          <IconButton icon="add" label={t("New question")} onClick={() => open(null)} />
        </div>

        <div
          ref={scroller}
          className="min-h-0 flex-1 overflow-y-auto px-3.5 py-4 md:px-5 md:py-6"
          onScroll={(e) => {
            const box = e.currentTarget;
            atEnd.current = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
          }}
        >
          <div className={cn("mx-auto flex flex-col gap-5", width)}>
            {!fresh && <h1 className="sr-only">{conversation?.title || liveHere?.question || t("Chat")}</h1>}
            {fresh ? (
              <div>
                <h1 className="mb-1.5 text-[21px] md:text-[25px]">{t("What would you like to know?")}</h1>
                <p className="mb-5 text-sm text-muted-foreground">
                  {t("Arkon answers from the documents and wiki pages that you may see, with sources to check.")}
                </p>
                {model && suggestions.length > 0 && (
                  <div className="grid gap-2.5 sm:grid-cols-2">
                    {suggestions.map((title) => {
                      const question = t("What are the main points of “{title}”?", { title });
                      return (
                        <button
                          key={title}
                          type="button"
                          className="rounded-lg border border-border bg-card px-3.5 py-3 text-left text-sm outline-none hover:border-primary focus-visible:ring-2 focus-visible:ring-ring"
                          onClick={() => void ask(question)}
                        >
                          {question}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : !conversation && !liveHere && (failed === id ? (
              <Button variant="outline" className="self-start" onClick={() => void load(id, true)}>{t("Try again")}</Button>
            ) : <p className="text-sm text-muted-foreground">{t("Loading…")}</p>)}

            {shownMessages.map((message, i) =>
              message.role === "user" ? (
                <UserQuestion key={message.id} text={message.text} files={filesOf(message)} onError={setError} />
              ) : (
                <AnswerView
                  key={message.id}
                  message={message}
                  models={models ?? []}
                  busy={live !== null || !model || toConfirm !== null}
                  activeSource={source?.messageId === message.id ? source.n : undefined}
                  onSource={(n) => setSource((old) => (old?.messageId === message.id && old.n === n ? null : { messageId: message.id, n }))}
                  onAgain={() => void ask(shownMessages[i - 1]?.text ?? "")}
                  onRate={(rating) => void rate(message, rating)}
                />
              ),
            )}
            {liveHere && (
              <>
                <UserQuestion text={liveHere.question} files={liveHere.files} onError={setError} />
                <LiveAnswerView live={liveHere} />
              </>
            )}
          </div>
        </div>

        {models && !model && (
          <p className="mx-3.5 mb-4 rounded-lg border border-border bg-card p-4 text-sm text-muted-foreground md:mx-5">
            {isAdmin
              ? t("The chat has no AI model yet. Add one in Settings, under “Chat models”.")
              : t("The chat has no AI model yet. Ask an administrator to add one.")}
          </p>
        )}
        {model && models && (
          <Composer
            input={input} text={text} onText={setText} models={models} model={model} onModel={chooseModel}
            styles={choices.styles} style={style} onStyle={setStyleId}
            asked={toConfirm} canKeep={internal !== null}
            onAsked={(yes) => {
              if (yes && toConfirm) {
                setAgreed(consent(toConfirm));
                setModelId(toConfirm.model_id);
              } else if (!asked && internal) setModelId(internal.model_id);
              setAsked(null);
            }}
            files={unsent} uploads={uploading} fileCount={fileCount}
            running={liveHere !== null}
            blocked={live !== null || toConfirm !== null || uploading.length > 0 || unsent.some((f) => f.state !== "ready")}
            wide={wide} first={fresh} error={error}
            onAttach={(files) => void attach(files)} onRemove={(file) => void removeFile(file)}
            onSend={() => {
              if (!uploading.length && unsent.every((f) => f.state === "ready")) void ask(text);
            }}
            onStop={() => void stop()}
          />
        )}
      </section>

      {source && (
        <>
          <div aria-hidden className="absolute inset-0 z-10 bg-foreground/40 xl:hidden" onClick={() => setSource(null)} />
          <SourcePanel key={`${source.messageId}-${source.n}`} open={source} onClose={() => setSource(null)} />
        </>
      )}
    </div>
  );
}

function UserQuestion({ text, files, onError }: { text: string; files: ChatFile[]; onError: (error: string) => void }) {
  const { t } = useI18n();
  async function save(file: ChatFile) {
    try {
      await apiDownload(`/api/chat/files/${file.id}`, file.name);
    } catch (e) {
      onError(reason(e, t("Action failed")));
    }
  }
  return (
    <div className="flex max-w-full flex-col items-end gap-1.5">
      <p className="max-w-[85%] rounded-[14px_14px_4px_14px] bg-primary px-3.5 py-2 break-words whitespace-pre-wrap text-primary-foreground">{text}</p>
      {files.length > 0 && (
        <div className="flex max-w-full flex-wrap justify-end gap-1.5">
          {files.map((file) => <FileChip key={file.id} file={file} onOpen={() => void save(file)} />)}
        </div>
      )}
    </div>
  );
}
