export type ChatModel = { model_id: string; name: string; in_house: boolean; images: boolean };

export type ChatStyle = { id: string; name: string };

/** What this person can choose, and what a new conversation starts with. */
export type ChatChoices = { styles: ChatStyle[]; style_id: string | null; model_id: string | null };

export type ChatSource = {
  n: number;
  kind: "page" | "source" | "file";
  id: string;
  title: string;
  label: string;
  page: number | null;
};

export type ChatStep = { kind: "search" | "read" | "skill" | "file" | "pictures"; text: string };

export type ChatNotice = {
  kind: "no_images" | "unread" | "partly" | "words_only" | "cut_off" | "incomplete";
  file?: string;
  pages?: number[];
  percent?: number;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  state: "running" | "done" | "stopped" | "failed";
  error: string | null;
  model_id: string | null;
  model_name: string | null;
  in_house: boolean | null;
  style_id: string | null;
  style_name: string | null;
  sources: ChatSource[];
  steps: ChatStep[];
  notices: ChatNotice[];
  rating: -1 | 1 | null;
  hidden: boolean;
};

export type ChatFile = {
  id: string;
  message_id: string | null;
  name: string;
  size: number;
  state: "reading" | "ready" | "failed";
  error: string | null;
  pages: number;
  unread_pages: number;
};

export type Conversation = { id: string; title: string; messages: ChatMessage[]; files: ChatFile[] };
export type ConversationEntry = { id: string; title: string; updated_at: string };

/** The answer that is being written now. */
export type LiveAnswer = {
  conversationId: string;
  messageId: string | null;
  question: string;
  files: ChatFile[];
  steps: ChatStep[];
  progress: { done: number; total: number } | null;
  text: string;
};

/** What the source panel shows. */
export type OpenSource = { messageId: string; n: number };
