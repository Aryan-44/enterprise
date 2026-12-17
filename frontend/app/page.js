"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";

import { supabase } from "./supabase-client";
import Markdown from "./wiki/Markdown";
import WikiPanel from "./wiki/WikiPanel";
import { hasActiveJobs, ingestJobsByDocument, wikiJobLabel } from "./wiki/status";

const suggestions = [
  "What is this document about?",
  "Summarize this document",
  "What are the key points?",
];

const API_UNAVAILABLE =
  "The document service is not responding right now. Please try again in a moment.";
const API_WAKING =
  "Starting the document service. This can take a few minutes...";
const SESSION_EXPIRED = "Your session has expired. Please sign in again.";
const API_WAKE_TIMEOUT_MS = 5 * 60 * 1000;
const API_WAKE_RETRY_DELAY_MS = 5000;
const API_WAKE_PING_INTERVAL_MS = 20000;
// While a document is being added to the wiki, its status is checked this often.
const WIKI_POLL_MS = 10000;
const BACKEND_URL = process.env.NEXT_PUBLIC_RAG_API_URL;
let lastWakePing = 0;

// Requests proxied through the frontend server never wake a sleeping Render
// backend; only a request sent straight to it does. The response is not needed.
function wakeBackend() {
  if (!BACKEND_URL || Date.now() - lastWakePing < API_WAKE_PING_INTERVAL_MS) return;
  lastWakePing = Date.now();
  fetch(`${BACKEND_URL}/api/health`, { mode: "no-cors", cache: "no-store" }).catch(() => {});
}

function isJson(response) {
  return (response.headers.get("content-type") || "").includes("application/json");
}

// While the hosted API is asleep, the website's /api answers with a JSON
// "backend_starting" error (or, from the host directly, its own non-JSON page),
// and the request never reached the API.
async function backendIsStarting(response) {
  if (![502, 503, 504].includes(response.status)) return false;
  if (!isJson(response)) return true;
  const data = await response.clone().json().catch(() => null);
  return data?.error_code === "backend_starting";
}

// Retrying is safe even for requests that create data, because a starting backend
// never received them. Network errors are retried only for GETs, because a request
// that changes data may already have been handled.
async function fetchApiWhileWaking(url, onWaiting, options) {
  const deadline = Date.now() + API_WAKE_TIMEOUT_MS;
  const isRead = !options?.method || options.method === "GET";
  while (true) {
    try {
      const response = await fetch(url, options);
      if (!(await backendIsStarting(response))) return response;
    } catch (error) {
      if (!(error instanceof TypeError) || !isRead) throw error;
    }
    wakeBackend();
    if (Date.now() >= deadline) throw new Error(API_UNAVAILABLE);
    onWaiting();
    await new Promise((resolve) => setTimeout(resolve, API_WAKE_RETRY_DELAY_MS));
  }
}

// Reads a server-sent event stream, calling onEvent(event, data) for each event.
async function readEventStream(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      let event = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      // Lines starting with ":" are keep-alive comments and carry no data.
      if (data.length) onEvent(event, JSON.parse(data.join("\n")));
    }
  }
}

// The assistant asks the user what they meant on a last line starting "Question for you:".
const CLARIFICATION_LINE = /^[\s*_>"'`]*question for you:[*_]*\s*(.+?)[\s*_]*$/i;

function splitClarification(content) {
  const lines = (content || "").trimEnd().split("\n");
  let last = lines.length - 1;
  while (last >= 0 && !lines[last].trim()) last -= 1;
  const match = last >= 0 ? lines[last].match(CLARIFICATION_LINE) : null;
  if (!match) return { body: content, clarification: null };
  return { body: lines.slice(0, last).join("\n").trimEnd(), clarification: match[1].trim() };
}

// Shown on a document while it is added; the server reports each stage as it starts.
const STAGE_LABELS = {
  waiting: "Waiting",
  uploading: "Uploading",
  fetching: "Fetching page",
  parsing: "Reading",
  ocr: "Reading scanned pages",
  embedding: "Embedding",
  saving: "Saving",
};

function failureMessage(error, fallback) {
  return error instanceof TypeError ? fallback : error.message || fallback;
}

function getChatTitle(text) {
  const title = text.trim();
  return title.length > 36 ? `${title.slice(0, 36).trimEnd()}…` : title;
}

// Where a document is in being added to the wiki, shown next to its name.
function WikiStatus({ job, onRetry }) {
  if (!job) return null;
  const label = wikiJobLabel(job);
  if (job.status === "failed") {
    return (
      <>
        <span className="wiki-status failed" title={job.error || undefined}>{label}</span>
        <button className="wiki-retry" onClick={onRetry} title={job.error || undefined} type="button">
          Retry
        </button>
      </>
    );
  }
  return (
    <span className={`wiki-status ${job.status}`}>
      {job.status === "running" && <span className="upload-spinner small" aria-hidden="true" />}
      {label}
    </span>
  );
}

function ChatApp({ userEmail, onSignOut, onSessionExpired }) {
  const [chats, setChats] = useState([]);
  const [activeChatId, setActiveChatId] = useState(null);
  const [question, setQuestion] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [loadingChats, setLoadingChats] = useState(true);
  const [wakingApi, setWakingApi] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [creatingChat, setCreatingChat] = useState(false);
  const [urlFormOpen, setUrlFormOpen] = useState(false);
  const [urlValue, setUrlValue] = useState("");
  const [confirmingRemoval, setConfirmingRemoval] = useState(null);
  // Replaced by the server's own limits once they load.
  const [limits, setLimits] = useState({ maxDocuments: 5, maxUploadMb: 10, wikiEnabled: false });
  // "chat" or "wiki", and where in the wiki the reader is.
  const [panel, setPanel] = useState("chat");
  const [wikiView, setWikiView] = useState({ kind: "index" });
  // Each chat's wiki pages and jobs, by chat ID, as /api/chats/{id}/wiki returns them.
  const [wikiOverviews, setWikiOverviews] = useState({});
  const bottomRef = useRef(null);
  const fileInputRef = useRef(null);
  const questionRef = useRef(null);
  const initializedRef = useRef(false);
  const activeChat = chats.find((chat) => chat.id === activeChatId);
  const lastMessage = activeChat?.messages[activeChat.messages.length - 1];
  const awaitingClarification =
    lastMessage?.role === "assistant" && !lastMessage.streaming && splitClarification(lastMessage.content).clarification;

  // Sends the signed-in user's access token (refreshed by Supabase when needed)
  // and waits for a sleeping backend to wake up.
  async function api(url, options = {}) {
    const { data } = await supabase.auth.getSession();
    const token = data.session?.access_token;
    if (!token) {
      onSessionExpired();
      throw new Error(SESSION_EXPIRED);
    }
    const response = await fetchApiWhileWaking(url, () => setWakingApi(true), {
      ...options,
      headers: { ...options.headers, Authorization: `Bearer ${token}` },
    });
    if (response.status === 401) {
      onSessionExpired();
      throw new Error(SESSION_EXPIRED);
    }
    return response;
  }

  useEffect(() => {
    if (initializedRef.current) return;
    initializedRef.current = true;

    async function loadChats() {
      try {
        let response = await api("/api/chats");
        if (!response.ok || !isJson(response)) throw new Error("Could not load saved chats.");
        let savedChats = await response.json();

        if (savedChats.length === 0) {
          response = await api("/api/chats", {
            method: "POST",
          });
          if (!response.ok || !isJson(response)) throw new Error("Could not create a new chat.");
          savedChats = [await response.json()];
        }

        loadLimits();
        setChats(
          savedChats.map((chat) => ({ ...chat, sending: false, uploading: false, error: "", pendingDocuments: [] })),
        );
        setActiveChatId(savedChats[0].id);
      } catch (error) {
        setLoadError(
          error instanceof TypeError
            ? API_UNAVAILABLE
            : error.message || "Could not load saved chats.",
        );
      } finally {
        setLoadingChats(false);
        setWakingApi(false);
      }
    }

    async function loadLimits() {
      try {
        const response = await api("/api/limits");
        const data = isJson(response) ? await response.json() : null;
        if (response.ok && data?.max_documents_per_chat > 0 && data?.max_upload_mb > 0) {
          setLimits({
            maxDocuments: data.max_documents_per_chat,
            maxUploadMb: data.max_upload_mb,
            wikiEnabled: data.wiki_enabled === true,
          });
        }
      } catch {
        // The defaults stay; the server still enforces its own limits.
      }
    }

    loadChats();
  }, []);

  function updateChat(chatId, update) {
    setChats((current) =>
      current.map((chat) => (chat.id === chatId ? update(chat) : chat)),
    );
  }

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeChat?.messages, activeChat?.sending]);

  // The wiki's pages and jobs for a chat. Failures are left for the next refresh.
  async function refreshWiki(chatId) {
    if (!limits.wikiEnabled || !chatId) return;
    try {
      const response = await api(`/api/chats/${chatId}/wiki`);
      if (response.ok && isJson(response)) {
        const overview = await response.json();
        setWikiOverviews((current) => ({ ...current, [chatId]: overview }));
      }
    } catch {
      // Shown as before until the next refresh.
    } finally {
      setWakingApi(false);
    }
  }

  const activeWiki = activeChatId ? wikiOverviews[activeChatId] : null;

  useEffect(() => {
    refreshWiki(activeChatId);
  }, [activeChatId, limits.wikiEnabled]);

  // While documents are being added to the active chat's wiki, check on them regularly.
  useEffect(() => {
    if (!hasActiveJobs(activeWiki)) return undefined;
    const timer = setTimeout(() => refreshWiki(activeChatId), WIKI_POLL_MS);
    return () => clearTimeout(timer);
  }, [activeWiki, activeChatId]);

  async function retryWiki(chatId, documentId) {
    try {
      await api(`/api/documents/${documentId}/wiki/retry`, { method: "POST" });
    } finally {
      setWakingApi(false);
      refreshWiki(chatId);
    }
  }

  function openWikiPage(slug) {
    setPanel("wiki");
    setWikiView({ kind: "page", slug });
  }

  async function startNewChat() {
    if (creatingChat) return;
    setCreatingChat(true);
    setLoadError("");
    try {
      const response = await api("/api/chats", {
        method: "POST",
      });
      const chat = isJson(response) ? await response.json() : null;
      if (!response.ok || !chat) {
        throw new Error(
          typeof chat?.detail === "string" ? chat.detail : "Could not create a new chat.",
        );
      }
      setChats((current) => [
        { ...chat, sending: false, uploading: false, error: "", pendingDocuments: [] },
        ...current,
      ]);
      setActiveChatId(chat.id);
      setQuestion("");
      setSidebarOpen(false);
    } catch (error) {
      setLoadError(
        error instanceof TypeError
          ? API_UNAVAILABLE
          : error.message || "Could not create a new chat.",
      );
    } finally {
      setCreatingChat(false);
      setWakingApi(false);
    }
  }

  function selectChat(chatId) {
    setActiveChatId(chatId);
    setQuestion("");
    setSidebarOpen(false);
    setWikiView({ kind: "index" });
  }

  async function sendMessage(value = question) {
    const text = value.trim();
    const chat = activeChat;
    // Asking while another document is still being added is fine: the answer uses the ready ones.
    if (!chat || !text || chat.sending) return;

    updateChat(chat.id, (current) => ({
      ...current,
      title: current.title === "New chat" ? getChatTitle(text) : current.title,
      messages: [...current.messages, { role: "user", content: text }],
      error: "",
      sending: true,
    }));
    setQuestion("");

    try {
      const response = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream, application/json" },
        body: JSON.stringify({
          chat_id: chat.id,
          question: text,
        }),
      });
      const contentType = response.headers.get("content-type") || "";
      if (response.ok && contentType.includes("text/event-stream") && response.body) {
        await receiveStreamedAnswer(chat.id, response);
        return;
      }
      // Fallback: a backend that answers in one piece.
      if (!isJson(response)) {
        throw new Error(API_UNAVAILABLE);
      }
      const data = await response.json();
      if (!response.ok) {
        const detail =
          typeof data.detail === "string" ? data.detail : "The request was rejected.";
        throw new Error(detail);
      }
      updateChat(chat.id, (current) => ({
        ...current,
        messages: [
          ...current.messages,
          { role: "assistant", content: data.answer, citations: data.citations || [] },
        ],
      }));
    } catch (requestError) {
      updateChat(chat.id, (current) => ({
        ...current,
        error:
          requestError instanceof TypeError
            ? API_UNAVAILABLE
            : requestError.message || "Could not get a response. Please try again.",
      }));
    } finally {
      updateChat(chat.id, (current) => ({ ...current, sending: false }));
      setWakingApi(false);
    }
  }

  function updateStreamingMessage(chatId, update) {
    updateChat(chatId, (current) => {
      const last = current.messages[current.messages.length - 1];
      if (!last?.streaming) return current;
      return { ...current, messages: [...current.messages.slice(0, -1), update(last)] };
    });
  }

  // Shows the answer as it is written, then swaps in the final text with its citations.
  async function receiveStreamedAnswer(chatId, response) {
    updateChat(chatId, (current) => ({
      ...current,
      messages: [...current.messages, { role: "assistant", content: "", citations: [], streaming: true }],
    }));
    let finished = false;
    let failure = "";
    try {
      await readEventStream(response, (event, data) => {
        if (event === "token") {
          updateStreamingMessage(chatId, (message) => ({ ...message, content: message.content + data.text }));
        } else if (event === "done") {
          finished = true;
          updateStreamingMessage(chatId, (message) => ({
            ...message,
            content: data.answer,
            citations: data.citations || [],
            streaming: false,
          }));
        } else if (event === "error") {
          failure = typeof data.detail === "string" ? data.detail : "";
        }
      });
    } finally {
      if (!finished) {
        // An unfinished answer was not saved, so it is not kept on screen either.
        updateChat(chatId, (current) => {
          const last = current.messages[current.messages.length - 1];
          return last?.streaming ? { ...current, messages: current.messages.slice(0, -1) } : current;
        });
      }
    }
    if (!finished) {
      throw new Error(failure || "The answer was interrupted. Please try again.");
    }
  }

  function handleSubmit(event) {
    event.preventDefault();
    sendMessage();
  }

  function updatePending(chatId, key, update) {
    updateChat(chatId, (current) => ({
      ...current,
      pendingDocuments: current.pendingDocuments.map((pending) =>
        pending.key === key ? { ...pending, ...update } : pending,
      ),
    }));
  }

  function dismissPending(chatId, key) {
    updateChat(chatId, (current) => ({
      ...current,
      pendingDocuments: current.pendingDocuments.filter((pending) => pending.key !== key),
    }));
  }

  // Adds a file or web page, showing each stage the server reaches, and moves it
  // to the attached documents when it is ready. A failure stays on the document.
  async function addDocument(chatId, key, url, options, fallbackError) {
    try {
      const response = await api(url, {
        ...options,
        headers: { ...options.headers, Accept: "text/event-stream, application/json" },
      });
      let data = null;
      const contentType = response.headers.get("content-type") || "";
      if (response.ok && contentType.includes("text/event-stream") && response.body) {
        let failure = "";
        await readEventStream(response, (event, payload) => {
          if (event === "stage") {
            updatePending(chatId, key, { stage: payload.stage, done: payload.done, total: payload.total });
          }
          else if (event === "done") data = payload;
          else if (event === "error") failure = typeof payload.detail === "string" ? payload.detail : "";
        });
        if (!data) {
          throw new Error(
            failure || "The connection was lost before the document was ready. Reload the page to see if it was added.",
          );
        }
      } else {
        // Checks that fail before any work starts come back as plain JSON errors.
        data = isJson(response) ? await response.json() : null;
        if (!response.ok) {
          throw new Error(
            typeof data?.detail === "string" ? data.detail : `${fallbackError} (HTTP ${response.status})`,
          );
        }
      }
      if (typeof data?.document_id !== "string" || typeof data?.filename !== "string") {
        throw new Error(fallbackError);
      }
      updateChat(chatId, (current) => ({
        ...current,
        title: current.title === "New chat" ? getChatTitle(data.filename.replace(/\.(pdf|docx)$/i, "")) : current.title,
        uploadedDocuments: [...current.uploadedDocuments, { documentId: data.document_id, filename: data.filename }],
        pendingDocuments: current.pendingDocuments.filter((pending) => pending.key !== key),
      }));
      if (data.wiki_status) refreshWiki(chatId);
      return true;
    } catch (error) {
      if (error.message === SESSION_EXPIRED) throw error;
      updatePending(chatId, key, { error: failureMessage(error, fallbackError) });
      return false;
    }
  }

  function queueDocuments(chat, names) {
    const queued = names.map((filename, index) => ({
      key: `${Date.now()}-${index}`,
      filename,
      stage: "waiting",
      error: "",
    }));
    updateChat(chat.id, (current) => ({
      ...current,
      error: "",
      uploading: true,
      // Earlier failures are cleared when something new is added.
      pendingDocuments: [...current.pendingDocuments.filter((pending) => !pending.error), ...queued],
    }));
    return queued.map((pending) => pending.key);
  }

  async function handleFileSelection(event) {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    const chat = activeChat;
    if (!chat || !files.length) return;

    if (chat.uploadedDocuments.length + files.length > limits.maxDocuments) {
      updateChat(chat.id, (current) => ({
        ...current,
        error: `You can attach up to ${limits.maxDocuments} documents to a chat.`,
      }));
      return;
    }

    const keys = queueDocuments(chat, files.map((file) => file.name));
    try {
      // One at a time: the server embeds one document at a time anyway.
      for (const [index, file] of files.entries()) {
        const formData = new FormData();
        formData.append("chat_id", chat.id);
        formData.append("file", file);
        if (file.size > limits.maxUploadMb * 1024 * 1024) {
          // Refused here rather than after uploading the whole file.
          updatePending(chat.id, keys[index], { error: `Documents must be ${limits.maxUploadMb} MB or smaller.` });
          continue;
        }
        updatePending(chat.id, keys[index], { stage: "uploading" });
        await addDocument(
          chat.id,
          keys[index],
          "/api/documents",
          { method: "POST", body: formData },
          "Could not add the document. Please try again.",
        );
      }
    } finally {
      updateChat(chat.id, (current) => ({ ...current, uploading: false }));
      setWakingApi(false);
    }
  }

  async function addUrl(event) {
    event.preventDefault();
    const chat = activeChat;
    const url = urlValue.trim();
    if (!chat || !url || chat.uploading) return;

    if (chat.uploadedDocuments.length >= limits.maxDocuments) {
      updateChat(chat.id, (current) => ({
        ...current,
        error: `You can attach up to ${limits.maxDocuments} documents to a chat.`,
      }));
      return;
    }

    const [key] = queueDocuments(chat, [url]);
    updateChat(chat.id, (current) => ({ ...current, fetchingUrl: true }));
    updatePending(chat.id, key, { stage: "fetching" });
    try {
      const added = await addDocument(
        chat.id,
        key,
        "/api/urls",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chat_id: chat.id, url }),
        },
        "Could not add the web page. Please try again.",
      );
      if (added) {
        setUrlValue("");
        setUrlFormOpen(false);
      }
    } finally {
      updateChat(chat.id, (current) => ({ ...current, uploading: false, fetchingUrl: false }));
      setWakingApi(false);
    }
  }

  async function removeDocument(documentId) {
    const chat = activeChat;
    if (!chat) return;

    setConfirmingRemoval(null);
    updateChat(chat.id, (current) => ({ ...current, error: "" }));
    try {
      const response = await api(
        `/api/documents/${documentId}`,
        { method: "DELETE" },
      );
      if (!response.ok) {
        throw new Error("Could not remove the uploaded document.");
      }
      updateChat(chat.id, (current) => ({
        ...current,
        uploadedDocuments: current.uploadedDocuments.filter(
          (document) => document.documentId !== documentId,
        ),
      }));
      // Its pages are taken out of the wiki in the background.
      refreshWiki(chat.id);
    } catch (removeError) {
      updateChat(chat.id, (current) => ({
        ...current,
        error:
          removeError instanceof TypeError
            ? API_UNAVAILABLE
            : removeError.message || "Could not remove the document. Please try again.",
      }));
    } finally {
      setWakingApi(false);
    }
  }

  return (
    <main className="app-layout">
      {sidebarOpen && (
        <button
          aria-label="Close chat navigation"
          className="sidebar-backdrop"
          onClick={() => setSidebarOpen(false)}
          type="button"
        />
      )}
      <aside className={`sidebar${sidebarOpen ? " sidebar-open" : ""}`}>
        <Link className="brand" href="/" aria-label="LLM WIKI home">
          <span className="brand-mark" aria-hidden="true">L</span>
          <span>LLM WIKI</span>
        </Link>
        <button
          className="new-chat-button"
          disabled={loadingChats || creatingChat}
          onClick={startNewChat}
          type="button"
        >
          <span aria-hidden="true">+</span>
          New chat
        </button>
        <nav className="chat-navigation" aria-label="Chat history">
          <span className="sidebar-label">YOUR CHATS</span>
          <div className="chat-history">
            {chats.map((chat) => (
              <button
                aria-current={chat.id === activeChatId ? "page" : undefined}
                className={`chat-history-item${chat.id === activeChatId ? " active" : ""}`}
                key={chat.id}
                onClick={() => selectChat(chat.id)}
                title={chat.title}
                type="button"
              >
                <span className="chat-history-icon" aria-hidden="true">▱</span>
                <span className="chat-history-title">{chat.title}</span>
              </button>
            ))}
          </div>
        </nav>
        <div className="sidebar-account">
          <span className="sidebar-account-email" title={userEmail}>{userEmail}</span>
          <button className="sign-out-button" onClick={onSignOut} type="button">
            Sign out
          </button>
        </div>
        <p className="sidebar-footer">
          Your chats and documents are private to your account and saved in the app&apos;s
          cloud database and file storage.
        </p>
      </aside>

      <section className="main-area">
        <header className="topbar">
          <button
            aria-label="Open chat navigation"
            className="menu-button"
            onClick={() => setSidebarOpen(true)}
            type="button"
          >
            <span aria-hidden="true">☰</span>
          </button>
          <span className="topbar-note">LLM WIKI</span>
        </header>

        <section className="chat-panel" aria-label="Document chat">
          <div className="chat-heading">
            <span className="eyebrow">YOUR RESEARCH SPACE</span>
            <h1>Ask your document.</h1>
            <p>Upload a PDF or DOCX, or add a web page, and ask questions about its contents.</p>
          </div>

          {loadError && <p className="error-message" role="alert">{loadError}</p>}

          {activeChat && limits.wikiEnabled && (
            <div className="panel-tabs" role="tablist" aria-label="Chat or wiki">
              {[["chat", "Chat"], ["wiki", "Wiki"]].map(([value, label]) => (
                <button
                  aria-selected={panel === value}
                  className={`panel-tab${panel === value ? " active" : ""}`}
                  key={value}
                  onClick={() => {
                    setPanel(value);
                    if (value === "wiki") refreshWiki(activeChat.id);
                  }}
                  role="tab"
                  type="button"
                >
                  {label}
                </button>
              ))}
            </div>
          )}

          {activeChat && limits.wikiEnabled && panel === "wiki" ? (
            <WikiPanel
              api={api}
              chatId={activeChat.id}
              documents={activeChat.uploadedDocuments}
              onChanged={() => refreshWiki(activeChat.id)}
              onViewChange={setWikiView}
              overview={activeWiki}
              view={wikiView}
              wikiEnabled={limits.wikiEnabled}
            />
          ) : (<>
          <div className="conversation" aria-live="polite">
            {loadingChats || (wakingApi && !activeChat) ? (
              <p className="chat-loading">
                {wakingApi ? API_WAKING : "Loading your saved chats..."}
              </p>
            ) : !activeChat ? (
              <div className="chat-loading">
                <p>Create a new chat to get started.</p>
                {loadError && (
                  <button
                    className="retry-button"
                    onClick={() => window.location.reload()}
                    type="button"
                  >
                    Try again
                  </button>
                )}
              </div>
            ) : activeChat.messages.length === 0 ? (
              <div className="welcome">
                <div className="document-icon" aria-hidden="true">↳</div>
                {activeChat.uploadedDocuments.length === 0 ? (
                  <>
                    <h2>Upload a document to get started.</h2>
                    <p>Use the + button below to attach a PDF or DOCX file, or the link button to add a web page.</p>
                  </>
                ) : (
                  <>
                    <h2>Where would you like to start?</h2>
                    <p>Ask a question about your document or try one of these.</p>
                    <div className="suggestions">
                      {suggestions.map((suggestion) => (
                        <button
                          className="suggestion"
                          key={suggestion}
                          onClick={() => sendMessage(suggestion)}
                          type="button"
                        >
                          {suggestion}<span aria-hidden="true">↗</span>
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </div>
            ) : (
              <div className="message-list">
                {activeChat.messages.map((message, index) => {
                  const { body, clarification } =
                    message.role === "assistant" && !message.streaming
                      ? splitClarification(message.content)
                      : { body: message.content, clarification: null };
                  const isLatest = index === activeChat.messages.length - 1;
                  return (
                  <article className={`message ${message.role}`} key={`${message.role}-${index}`}>
                    <span className="message-label">
                      {message.role === "user" ? "YOU" : "LLM WIKI"}
                    </span>
                    {message.streaming && !message.content ? (
                      <p className="typing" aria-label="Thinking"><i /><i /><i /></p>
                    ) : message.role === "assistant" ? (
                      body && (
                        <div aria-busy={message.streaming || undefined}>
                          <Markdown className="message-markdown">{body}</Markdown>
                        </div>
                      )
                    ) : (
                      body && <p>{body}</p>
                    )}
                    {clarification && (
                      <div className="clarification">
                        <span className="clarification-label">QUESTION FOR YOU</span>
                        <p className="clarification-text">{clarification}</p>
                        {isLatest && (
                          <button
                            className="clarification-button"
                            onClick={() => {
                              setQuestion("");
                              questionRef.current?.focus();
                            }}
                            type="button"
                          >
                            Explain what you meant
                          </button>
                        )}
                      </div>
                    )}
                    {message.citations?.length > 0 && (
                      <div className="message-sources">
                        <span className="message-sources-label">SOURCES</span>
                        <ol>
                          {message.citations.map((citation) => (
                            <li key={citation.index}>
                              <details>
                                <summary>
                                  <span className="source-index">[{citation.index}]</span>{" "}
                                  {citation.filename}
                                  {citation.page_or_section && (
                                    <span className="source-location"> · {citation.page_or_section}</span>
                                  )}
                                </summary>
                                <p className="source-snippet">{citation.snippet}</p>
                                {citation.kind === "wiki" && (
                                  <p className="source-wiki">
                                    {citation.sources?.length > 0 && (
                                      <span>
                                        From{" "}
                                        {citation.sources
                                          .map((source) => [source.filename, source.page_or_section].filter(Boolean).join(" "))
                                          .join("; ")}
                                        .{" "}
                                      </span>
                                    )}
                                    {limits.wikiEnabled && (
                                      <button className="wiki-link" onClick={() => openWikiPage(citation.wiki_slug)} type="button">
                                        Open the wiki page
                                      </button>
                                    )}
                                  </p>
                                )}
                              </details>
                            </li>
                          ))}
                        </ol>
                      </div>
                    )}
                  </article>
                  );
                })}
                {activeChat.sending && !activeChat.messages[activeChat.messages.length - 1]?.streaming && (
                  <div className="message assistant">
                    <span className="message-label">LLM WIKI</span>
                    <p className="typing" aria-label="Thinking"><i /><i /><i /></p>
                  </div>
                )}
                <div ref={bottomRef} />
              </div>
            )}
          </div>

          {activeChat?.error && <p className="error-message" role="alert">{activeChat.error}</p>}

          {activeChat && (activeChat.uploadedDocuments.length > 0 || activeChat.pendingDocuments.length > 0) && (
            <div className="uploaded-documents" aria-label="Attached documents">
              {activeChat.uploadedDocuments.map(({ documentId, filename }) =>
                confirmingRemoval === documentId ? (
                  <span className="uploaded-document confirming" key={documentId} role="group" aria-label={`Remove ${filename}?`}>
                    <span className="uploaded-document-name" title={filename}>Remove {filename}?</span>
                    <button className="confirm-remove" onClick={() => removeDocument(documentId)} type="button">
                      Remove
                    </button>
                    <button className="cancel-remove" autoFocus onClick={() => setConfirmingRemoval(null)} type="button">
                      Keep
                    </button>
                  </span>
                ) : (
                  <span className="uploaded-document" key={documentId}>
                    <span className="uploaded-document-name" title={filename}>{filename}</span>
                    {limits.wikiEnabled && <WikiStatus
                      job={ingestJobsByDocument(activeWiki?.jobs)[documentId]}
                      onRetry={() => retryWiki(activeChat.id, documentId)}
                    />}
                    <button
                      aria-label={`Remove ${filename}`}
                      disabled={activeChat.sending || activeChat.uploading}
                      onClick={() => setConfirmingRemoval(documentId)}
                      type="button"
                    >
                      ×
                    </button>
                  </span>
                ),
              )}
              {activeChat.pendingDocuments.map(({ key, filename, stage, done, total, error }) => (
                <span
                  className={`uploaded-document ${error ? "failed" : "pending"}`}
                  key={key}
                  role="status"
                >
                  {!error && <span className="upload-spinner small" aria-hidden="true" />}
                  <span className="uploaded-document-name" title={filename}>{filename}</span>
                  <span className="uploaded-document-stage" title={error || undefined}>
                    {error
                      ? `Failed: ${error}`
                      : `${STAGE_LABELS[stage] || "Working"}${total ? ` ${done} of ${total}` : ""}…`}
                  </span>
                  {error && (
                    <button
                      aria-label={`Dismiss ${filename}`}
                      onClick={() => dismissPending(activeChat.id, key)}
                      type="button"
                    >
                      ×
                    </button>
                  )}
                </span>
              ))}
            </div>
          )}

          {activeChat && urlFormOpen && (
            <form className="url-form" onSubmit={addUrl}>
              <label className="visually-hidden" htmlFor="page-url">Web page URL</label>
              <input
                autoFocus
                disabled={activeChat.uploading}
                id="page-url"
                onChange={(event) => setUrlValue(event.target.value)}
                placeholder="https://example.com/article"
                required
                type="url"
                value={urlValue}
              />
              <button
                className="url-form-add"
                disabled={!urlValue.trim() || activeChat.uploading || activeChat.sending}
                type="submit"
              >
                {activeChat.fetchingUrl ? "Adding..." : "Add page"}
              </button>
              <button
                aria-label="Close web page form"
                className="url-form-close"
                disabled={activeChat.uploading}
                onClick={() => setUrlFormOpen(false)}
                type="button"
              >
                ×
              </button>
            </form>
          )}

          {activeChat && <form className="composer" onSubmit={handleSubmit}>
            <input
              accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
              className="visually-hidden"
              disabled={activeChat.uploading || activeChat.sending}
              multiple
              onChange={handleFileSelection}
              ref={fileInputRef}
              type="file"
            />
            <button
              aria-label="Upload PDF or DOCX documents"
              className="upload-button"
              disabled={
                activeChat.uploading ||
                activeChat.sending ||
                activeChat.uploadedDocuments.length >= limits.maxDocuments
              }
              onClick={() => fileInputRef.current?.click()}
              title="Upload PDF or DOCX documents"
              type="button"
            >
              {activeChat.uploading && !activeChat.fetchingUrl
                ? <span className="upload-spinner" aria-hidden="true" />
                : "+"}
            </button>
            <button
              aria-expanded={urlFormOpen}
              aria-label="Add a web page"
              className="upload-button link-button"
              disabled={
                activeChat.uploading ||
                activeChat.sending ||
                activeChat.uploadedDocuments.length >= limits.maxDocuments
              }
              onClick={() => setUrlFormOpen((open) => !open)}
              title="Add a web page"
              type="button"
            >
              {activeChat.fetchingUrl ? (
                <span className="upload-spinner" aria-hidden="true" />
              ) : (
                <svg aria-hidden="true" fill="none" height="18" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" viewBox="0 0 24 24" width="18">
                  <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
                  <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
                </svg>
              )}
            </button>
            <label className="visually-hidden" htmlFor="question">Ask a question</label>
            <textarea
              id="question"
              ref={questionRef}
              onChange={(event) => setQuestion(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  handleSubmit(event);
                }
              }}
              placeholder={
                awaitingClarification
                  ? "Explain what you meant, e.g. “By linked I mean how the plan tests the problem statement”"
                  : "Ask a question about your document..."
              }
              rows={1}
              value={question}
            />
            <button
              className="send-button"
              disabled={!question.trim() || activeChat.sending}
              type="submit"
              aria-label="Send question"
            >
              <span aria-hidden="true">↑</span>
            </button>
          </form>
          }
          <p className="upload-hint" aria-live="polite">
            {wakingApi && activeChat
              ? API_WAKING
              : activeChat?.uploading
                ? activeChat.uploadedDocuments.length
                  ? "You can ask about the ready documents while the others are added."
                  : "You can ask questions as soon as a document is ready."
                : `Attach up to ${limits.maxDocuments} PDF or DOCX files (${limits.maxUploadMb} MB max each) or web pages.`}
          </p>
          </>)}
          <p className="disclaimer">
            Answers are based on the document context and may need verification.
          </p>
        </section>
      </section>
    </main>
  );
}

function SignIn({ notice }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [signingIn, setSigningIn] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    if (!supabase || signingIn) return;
    setSigningIn(true);
    setError("");
    const { error: signInError } = await supabase.auth.signInWithPassword({
      email: email.trim(),
      password,
    });
    if (signInError) {
      setError(
        signInError.status === 400
          ? "Incorrect email or password."
          : "Could not reach the sign-in service. Please try again.",
      );
    }
    setSigningIn(false);
  }

  return (
    <main className="auth-page">
      <form className="auth-card" onSubmit={handleSubmit}>
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">L</span>
          <span>LLM WIKI</span>
        </div>
        <h1>Sign in</h1>
        <p className="auth-intro">Sign in to see your chats and documents.</p>
        {!supabase && (
          <p className="error-message" role="alert">
            Sign-in is not configured. Set NEXT_PUBLIC_SUPABASE_URL and
            NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY for the frontend.
          </p>
        )}
        {notice && !error && <p className="auth-notice" role="status">{notice}</p>}
        <label className="auth-field">
          <span>Email</span>
          <input
            autoComplete="email"
            onChange={(event) => setEmail(event.target.value)}
            required
            type="email"
            value={email}
          />
        </label>
        <label className="auth-field">
          <span>Password</span>
          <input
            autoComplete="current-password"
            onChange={(event) => setPassword(event.target.value)}
            required
            type="password"
            value={password}
          />
        </label>
        {error && <p className="error-message" role="alert">{error}</p>}
        <button className="auth-submit" disabled={!supabase || signingIn} type="submit">
          {signingIn ? "Signing in..." : "Sign in"}
        </button>
        <p className="auth-help">
          Accounts are created by the administrator. If you&apos;ve forgotten your
          password, ask them to reset it.
        </p>
      </form>
    </main>
  );
}

export default function Home() {
  // undefined while the saved session is being read; null when signed out.
  const [session, setSession] = useState(undefined);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    // Start waking the backend while the user signs in.
    wakeBackend();
    if (!supabase) {
      setSession(null);
      return undefined;
    }
    supabase.auth.getSession().then(({ data }) => setSession(data.session ?? null));
    const { data } = supabase.auth.onAuthStateChange((_event, newSession) => {
      setSession(newSession);
      if (newSession) setNotice("");
    });
    return () => data.subscription.unsubscribe();
  }, []);

  async function signOut(message = "") {
    setNotice(message);
    await supabase?.auth.signOut();
  }

  if (session === undefined) {
    return (
      <main className="auth-page">
        <p className="chat-loading">Loading...</p>
      </main>
    );
  }
  if (!session) return <SignIn notice={notice} />;
  return (
    <ChatApp
      key={session.user.id}
      onSessionExpired={() => signOut(SESSION_EXPIRED)}
      onSignOut={() => signOut()}
      userEmail={session.user.email}
    />
  );
}
