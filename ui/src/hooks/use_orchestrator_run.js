// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchSSE } from "../app/_fetch_sse";

const POLL_MS = 2000;

// Split an SSE buffer into complete `event:` / `data:` blocks and the rest
// (an unfinished block, kept for the next chunk).
export const parseSSEBuffer = (buffer) => {
  const blocks = buffer.split("\n\n");
  const rest = blocks.pop();
  const events = [];
  blocks.forEach((block) => {
    let type = null;
    let data = "";
    block.split("\n").forEach((line) => {
      if (line.startsWith("event:")) type = line.substring(6).trim();
      else if (line.startsWith("data:")) data += line.substring(5).trim();
    });
    if (!type) return;
    try {
      events.push({ type, data: data ? JSON.parse(data) : {} });
    } catch (e) {
      console.log("Failed to parse orchestrator run event:", block, e);
    }
  });
  return { events, rest };
};

/*
 A run of an orchestrated workflow on the server (/api/orchestrator/<workflow>).

 The server advances the run and keeps its state; this hook starts and resumes
 it, relays its streamed events, and reads the run back (GET runs/{id}) after
 events, on reconnect, and every pollMs while the server says it is running.

 route:                 e.g. "/api/orchestrator/delivery"
 onRun(run):            the run as GET runs/{id} returns it, after every change
 onEvent({type, data}): each streamed event; interrupt sets `review`
 Events whose type is in quietEvents (e.g. task_log) do not trigger a re-read.

 A run the server reports as interrupted (cut off mid-step by a restart) or
 errored (a step raised) is in `stopped` ({interrupted, errored, error}) until
 recover() continues it from where it stopped.
*/
const useOrchestratorRun = (route, { onRun, onEvent, quietEvents = ["task_log"] } = {}) => {
  const [runId, setRunId] = useState(null);
  const [running, setRunning] = useState(false);
  const [review, setReview] = useState(null);
  const [stopped, setStopped] = useState(null);
  const runIdRef = useRef(null);
  const callbacks = useRef({ onRun, onEvent });
  callbacks.current = { onRun, onEvent };

  const setCurrentRun = (id) => {
    runIdRef.current = id;
    setRunId(id);
  };

  const refresh = useCallback(async (id = runIdRef.current) => {
    if (!id) return null;
    try {
      const response = await fetch(
        `${route}/runs/${encodeURIComponent(id)}`,
        { credentials: "include" },
      );
      if (!response.ok) return null;
      const run = await response.json();
      setReview(run.review || null);
      setStopped(
        run.interrupted || run.errored
          ? { interrupted: Boolean(run.interrupted), errored: Boolean(run.errored), error: run.error || null }
          : null,
      );
      callbacks.current.onRun?.(run);
      return run;
    } catch (e) {
      console.log("Failed to read orchestrator run", e);
      return null;
    }
  }, [route]);

  const stream = useCallback(
    (url, body) =>
      new Promise((resolve) => {
        let buffer = "";
        let id = null;
        setRunning(true);
        setReview(null);
        setStopped(null);
        fetchSSE(
          url,
          { method: "POST", body: JSON.stringify(body) },
          {
            onMessageHandle: (chunk, response) => {
              if (!id) {
                id = response?.headers?.get("X-Run-Id") || runIdRef.current;
                if (id && id !== runIdRef.current) setCurrentRun(id);
              }
              const parsed = parseSSEBuffer(buffer + chunk);
              buffer = parsed.rest;
              parsed.events.forEach((event) => {
                if (event.type === "interrupt") setReview(event.data);
                callbacks.current.onEvent?.(event);
              });
              if (parsed.events.some((event) => !quietEvents.includes(event.type))) {
                refresh(id);
              }
            },
            onErrorHandle: (error) => {
              setRunning(false);
              callbacks.current.onEvent?.({
                type: "error",
                data: { message: error?.message || `${error?.type || "Request failed"}` },
              });
              resolve(null);
            },
            onFinish: async () => {
              setRunning(false);
              await refresh(id);
              resolve(id);
            },
          },
        );
      }),
    [refresh],
  );

  // body: the workflow's start request, as its API expects it
  const start = useCallback(
    (body) => stream(`${route}/runs`, body),
    [stream, route],
  );

  // action and extra: the workflow's review decision
  const resume = useCallback(
    (action, extra = {}) => {
      const id = runIdRef.current;
      if (!id) return Promise.resolve(null);
      return stream(
        `${route}/runs/${encodeURIComponent(id)}/resume`,
        { action, ...extra },
      );
    },
    [stream, route],
  );

  // Continue an interrupted or errored run from where it stopped.
  const recover = useCallback(() => {
    const id = runIdRef.current;
    if (!id) return Promise.resolve(null);
    return stream(`${route}/runs/${encodeURIComponent(id)}/recover`, {});
  }, [stream, route]);

  // Pick a run up again (after a page reload) from its id. The server keeps
  // a run going without the page, so while it is running, read it again
  // every pollMs until it stops for review or finishes.
  const pollTimer = useRef(null);
  const stopPolling = () => {
    if (pollTimer.current) clearTimeout(pollTimer.current);
    pollTimer.current = null;
  };
  useEffect(() => stopPolling, []);

  const reconnect = useCallback(
    async (id, pollMs = POLL_MS) => {
      stopPolling();
      if (!id) return null;
      setCurrentRun(id);
      const run = await refresh(id);
      if (run?.running && runIdRef.current === id) {
        setRunning(true);
        pollTimer.current = setTimeout(() => reconnect(id, pollMs), pollMs);
      } else if (run) {
        setRunning(false);
      }
      return run;
    },
    [refresh],
  );

  const forget = useCallback(() => {
    stopPolling();
    setCurrentRun(null);
    setReview(null);
    setStopped(null);
  }, []);

  return { runId, running, review, stopped, start, resume, recover, reconnect, refresh, forget };
};

export default useOrchestratorRun;
