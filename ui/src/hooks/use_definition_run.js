// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchSSE } from "../app/_fetch_sse";

export const DEFINITION_ROUTE = "/api/orchestrator/definition";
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
      console.log("Failed to parse definition run event:", block, e);
    }
  });
  return { events, rest };
};

/*
 A Project Definition workflow run on the server (AGENTS_DEFINITION).

 The server runs the stages, saves the cards and the project's workflow record;
 this hook starts and resumes runs, and after each event reads the run back and
 hands its workflow record to onWorkflow, so the page shows the server's state.

 onWorkflow(workflow, run): the run's workflow record, after every change
 onEvent({type, data}):     each streamed event (stage_started, stage_cards,
                            stage_spec, interrupt, done, error)
*/
const useDefinitionRun = ({ onWorkflow, onEvent } = {}) => {
  const [runId, setRunId] = useState(null);
  const [running, setRunning] = useState(false);
  const [review, setReview] = useState(null);
  const runIdRef = useRef(null);
  const callbacks = useRef({ onWorkflow, onEvent });
  callbacks.current = { onWorkflow, onEvent };

  const setCurrentRun = (id) => {
    runIdRef.current = id;
    setRunId(id);
  };

  const refresh = useCallback(async (id = runIdRef.current) => {
    if (!id) return null;
    try {
      const response = await fetch(
        `${DEFINITION_ROUTE}/runs/${encodeURIComponent(id)}`,
        { credentials: "include" },
      );
      if (!response.ok) return null;
      const run = await response.json();
      setReview(run.review || null);
      callbacks.current.onWorkflow?.(run.workflow, run);
      return run;
    } catch (e) {
      console.log("Failed to read definition run", e);
      return null;
    }
  }, []);

  const stream = useCallback(
    (url, body) =>
      new Promise((resolve) => {
        let buffer = "";
        let id = null;
        setRunning(true);
        setReview(null);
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
              if (parsed.events.length > 0) refresh(id);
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

  const start = useCallback(
    ({ projectId, brief, stageKeys, autoPilot = false, withSpecs = false }) =>
      stream(`${DEFINITION_ROUTE}/runs`, {
        project_id: projectId,
        brief,
        stage_keys: stageKeys,
        auto_pilot: autoPilot,
        with_specs: withSpecs,
      }),
    [stream],
  );

  // action: approve | refine (instruction) | edit (cards) | skip
  const resume = useCallback(
    (action, extra = {}) => {
      const id = runIdRef.current;
      if (!id) return Promise.resolve(null);
      return stream(
        `${DEFINITION_ROUTE}/runs/${encodeURIComponent(id)}/resume`,
        { action, ...extra },
      );
    },
    [stream],
  );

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
  }, []);

  return { runId, running, review, start, resume, reconnect, refresh, forget };
};

export default useDefinitionRun;
