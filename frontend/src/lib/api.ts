/**
 * API Client — Fetch wrapper with JWT auth.
 * All API calls go through this module.
 */

import { readEvents, type StreamEvent } from "@/lib/event-stream";
import { errorDetail, validationMessages } from "@/lib/i18n/core";
import { currentServerText, currentText } from "@/lib/i18n/current";
import { msg, type Message } from "@/lib/i18n/dictionary";

const API_BASE = process.env.NEXT_PUBLIC_API_URL !== undefined ? process.env.NEXT_PUBLIC_API_URL : "http://localhost:5055";
const REQUEST_TIMEOUT_MS = 30_000;

type RequestOptions = {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
  timeoutMs?: number;
};

class ApiError extends Error {
  /** 0 without an answer: the server was not reached, or `timedOut`. */
  status: number;
  data: unknown;
  timedOut = false;

  constructor(status: number, message: string, data?: unknown) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

/** Texts for answers without a readable reason, for example from the gateway. */
const STATUS_TEXTS: Record<number, Message> = {
  401: msg("You are signed out. Sign in again."),
  403: msg("You do not have permission to do this."),
  404: msg("This item was not found."),
  413: msg("The file or request is too large."),
  429: msg("Too many requests. Wait a minute and try again."),
};

/** The error of a refused request, with a message in the language of the page. */
async function refusal(res: Response): Promise<ApiError> {
  const data: unknown = await res.json().catch(() => null);
  const reasons = validationMessages(data).map(currentServerText);
  const detail = errorDetail(data);
  if (detail) reasons.push(currentServerText(detail));
  const message =
    reasons.join(" ") ||
    (Object.hasOwn(STATUS_TEXTS, res.status)
      ? currentText(STATUS_TEXTS[res.status])
      : res.status >= 500
        ? currentText("The server cannot answer right now. Try again later. (Error {status})", { status: res.status })
        : currentText("The request failed. (Error {status})", { status: res.status }));
  return new ApiError(res.status, message, data);
}

/** The error of a request that got no answer at all. */
function connectionError(err: unknown, timedOut: string): ApiError {
  if (!(err instanceof DOMException && err.name === "AbortError")) {
    return new ApiError(0, currentText("Cannot reach the server. Check your connection and try again."));
  }
  const error = new ApiError(0, timedOut);
  error.timedOut = true;
  return error;
}

function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem("arkon_token");
}

export function setToken(token: string) {
  localStorage.setItem("arkon_token", token);
}

export function clearToken() {
  localStorage.removeItem("arkon_token");
}

export async function api<T = unknown>(
  path: string,
  options: RequestOptions = {}
): Promise<T> {
  const { method = "GET", body, headers = {}, timeoutMs = REQUEST_TIMEOUT_MS } = options;
  const token = getToken();

  const controller = new AbortController();
  const timerId = setTimeout(() => controller.abort(), timeoutMs);

  const config: RequestInit = {
    method,
    signal: controller.signal,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}), // i18n-ignore: HTTP header
      ...headers,
    },
  };

  if (body && method !== "GET") {
    config.body = JSON.stringify(body);
  }

  let res: Response;
  const fullUrl = `${API_BASE}${path}`;
  try {
    res = await fetch(fullUrl, config);
  } catch (err) {
    throw connectionError(err, currentText("The server took too long to answer."));
  } finally {
    clearTimeout(timerId);
  }

  if (!res.ok) throw await refusal(res);

  // Handle empty responses (204, etc.)
  const text = await res.text();
  if (!text) return {} as T;
  return JSON.parse(text);
}

/**
 * Upload a file via multipart/form-data.
 */
export async function apiUpload<T = unknown>(
  path: string,
  formData: FormData,
  timeoutMs = 120_000
): Promise<T> {
  const token = getToken();
  const controller = new AbortController();
  const timerId = setTimeout(() => controller.abort(), timeoutMs);

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: "POST",
      signal: controller.signal,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}), // i18n-ignore: HTTP header
      },
      body: formData,
    });
  } catch (err) {
    throw connectionError(err, currentText("The upload took too long and was stopped."));
  } finally {
    clearTimeout(timerId);
  }

  if (!res.ok) throw await refusal(res);

  return res.json();
}

/** Ask, and read the answer while it is written. Ends with the stream or with `signal`. */
export async function* apiStream(path: string, body: unknown, signal: AbortSignal): AsyncGenerator<StreamEvent> {
  const token = getToken();
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: "POST",
      signal,
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}), // i18n-ignore: HTTP header
      },
      body: JSON.stringify(body),
    });
  } catch (err) {
    throw connectionError(err, currentText("The server took too long to answer."));
  }
  if (!res.ok || !res.body) throw await refusal(res);
  yield* readEvents(res.body);
}

/** Save a file that needs the sign-in header, so a plain link cannot load it. */
export async function apiDownload(path: string, name: string): Promise<void> {
  const token = getToken();
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {}, // i18n-ignore: HTTP header
    });
  } catch (err) {
    throw connectionError(err, currentText("The server took too long to answer."));
  }
  if (!res.ok) throw await refusal(res);
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export { ApiError };
