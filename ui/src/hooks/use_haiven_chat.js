// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { useCallback, useRef, useState } from "react";
import { fetchSSE } from "../app/_fetch_sse";
import { parseSSEBuffer } from "./use_orchestrator_run";

export const CHAT_ROUTE = "/api/orchestrator/chat";

/*
 A chat thread with the Haiven coordinator (/api/orchestrator/chat).

 send(text) starts a turn (a new thread the first time), decide(type, extra)
 answers a pending approval (approve | edit {args} | reject {message}), and
 load(threadId) reads a thread back after a reload. While a turn streams,
 content is appended to the last assistant message and steps, todos, runs and
 the approval are kept as they arrive.
*/
const useHaivenChat = ({ onError } = {}) => {
  const [threadId, setThreadId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [steps, setSteps] = useState([]);
  const [todos, setTodos] = useState([]);
  const [runs, setRuns] = useState([]);
  const [approval, setApproval] = useState(null);
  const [answering, setAnswering] = useState(false);
  const threadRef = useRef(null);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;

  const rememberThread = (id) => {
    threadRef.current = id;
    setThreadId(id);
  };

  const appendContent = (text) =>
    setMessages((previous) => {
      const last = previous[previous.length - 1];
      if (last && last.role === "assistant" && last.streaming) {
        return [...previous.slice(0, -1), { ...last, content: last.content + text }];
      }
      return [...previous, { role: "assistant", content: text, streaming: true }];
    });

  const closeStreaming = () =>
    setMessages((previous) =>
      previous.map((message) => (message.streaming ? { role: message.role, content: message.content } : message)),
    );

  const handle = ({ type, data }) => {
    if (type === "content") appendContent(data.text || "");
    else if (type === "todos") setTodos(data.todos || []);
    else if (type === "step") setSteps((previous) => [...previous, data]);
    else if (type === "run") {
      setRuns((previous) =>
        previous.some((run) => run.runId === data.runId)
          ? previous
          : [...previous, { workflow: data.workflow, runId: data.runId, projectId: data.projectId }],
      );
    } else if (type === "approval") setApproval(data);
    else if (type === "error") onErrorRef.current?.(data.message || "The coordinator failed");
  };

  const stream = useCallback(
    (url, body) =>
      new Promise((resolve) => {
        let buffer = "";
        setAnswering(true);
        setApproval(null);
        fetchSSE(
          url,
          { method: "POST", body: JSON.stringify(body) },
          {
            onMessageHandle: (chunk, response) => {
              const id = response?.headers?.get("X-Thread-Id");
              if (id && id !== threadRef.current) rememberThread(id);
              const parsed = parseSSEBuffer(buffer + chunk);
              buffer = parsed.rest;
              parsed.events.forEach(handle);
            },
            onErrorHandle: (error) => {
              setAnswering(false);
              closeStreaming();
              onErrorRef.current?.(error?.message || `${error?.type || "Request failed"}`);
              resolve();
            },
            onFinish: () => {
              setAnswering(false);
              closeStreaming();
              resolve();
            },
          },
        );
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const send = useCallback(
    (text) => {
      setMessages((previous) => [...previous, { role: "user", content: text }]);
      return stream(CHAT_ROUTE, {
        message: text,
        ...(threadRef.current ? { thread_id: threadRef.current } : {}),
      });
    },
    [stream],
  );

  const decide = useCallback(
    (type, extra = {}) => {
      if (!threadRef.current) return Promise.resolve();
      return stream(`${CHAT_ROUTE}/${encodeURIComponent(threadRef.current)}/resume`, { type, ...extra });
    },
    [stream],
  );

  const load = useCallback(async (id) => {
    if (!id) return null;
    try {
      const response = await fetch(`${CHAT_ROUTE}/${encodeURIComponent(id)}`, { credentials: "include" });
      if (!response.ok) return null;
      const thread = await response.json();
      rememberThread(thread.threadId);
      setMessages(thread.messages || []);
      setTodos(thread.todos || []);
      setRuns(thread.runs || []);
      setApproval(thread.approval || null);
      setAnswering(Boolean(thread.answering));
      return thread;
    } catch (e) {
      return null;
    }
  }, []);

  const reset = useCallback(() => {
    rememberThread(null);
    setMessages([]);
    setSteps([]);
    setTodos([]);
    setRuns([]);
    setApproval(null);
  }, []);

  return { threadId, messages, steps, todos, runs, approval, answering, send, decide, load, reset };
};

export default useHaivenChat;
