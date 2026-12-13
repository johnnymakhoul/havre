// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { renderHook, act, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import useDefinitionRun, { parseSSEBuffer } from "../hooks/use_definition_run";

vi.mock("react-toastify", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

const sse = (type, data) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;

// A streamed response whose body arrives in the given chunks.
const streamResponse = (chunks, runId = "run-1") => {
  const encoder = new TextEncoder();
  const body = new ReadableStream({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream", "X-Run-Id": runId },
  });
};

const runResponse = (overrides = {}) =>
  new Response(
    JSON.stringify({
      runId: "run-1",
      workflow: { projectId: "p1", runId: "run-1", stages: [], status: "in-progress" },
      paused: true,
      review: { stage: "objectives", reason: "review" },
      running: false,
      done: false,
      ...overrides,
    }),
    { status: 200, headers: { "Content-Type": "application/json" } },
  );

describe("parseSSEBuffer", () => {
  it("returns complete events and keeps an unfinished block", () => {
    const { events, rest } = parseSSEBuffer(
      sse("stage_started", { stage: "a" }) + "event: stage_cards\ndata: {\"st",
    );
    expect(events).toEqual([{ type: "stage_started", data: { stage: "a" } }]);
    expect(rest).toBe('event: stage_cards\ndata: {"st');
  });
});

describe("useDefinitionRun", () => {
  let fetchMock;

  beforeEach(() => {
    fetchMock = vi.fn();
    global.fetch = fetchMock;
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("starts a run, streams its events and hands over the run's workflow", async () => {
    const events = [
      sse("stage_started", { stage: "objectives" }),
      sse("stage_cards", { stage: "objectives", cards: [{ title: "A" }] }),
      sse("interrupt", { stage: "objectives", reason: "review" }),
    ].join("");
    // the events arrive split across chunks
    fetchMock.mockImplementation((url, options) =>
      Promise.resolve(
        options?.method === "POST"
          ? streamResponse([events.slice(0, 30), events.slice(30, 90), events.slice(90)])
          : runResponse(),
      ),
    );
    const onWorkflow = vi.fn();
    const onEvent = vi.fn();
    const { result } = renderHook(() => useDefinitionRun({ onWorkflow, onEvent }));

    await act(async () => {
      await result.current.start({
        projectId: "p1",
        brief: "Build a shop",
        stageKeys: ["objectives"],
        autoPilot: false,
      });
    });

    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/orchestrator/definition/runs");
    expect(JSON.parse(options.body)).toEqual({
      project_id: "p1",
      brief: "Build a shop",
      stage_keys: ["objectives"],
      auto_pilot: false,
      with_specs: false,
    });
    expect(onEvent.mock.calls.map(([event]) => event.type)).toEqual([
      "stage_started",
      "stage_cards",
      "interrupt",
    ]);
    expect(result.current.runId).toBe("run-1");
    expect(result.current.running).toBe(false);
    expect(result.current.review).toEqual({ stage: "objectives", reason: "review" });
    expect(onWorkflow).toHaveBeenCalledWith(
      expect.objectContaining({ runId: "run-1" }),
      expect.objectContaining({ paused: true }),
    );
  });

  it("resumes the current run with a review decision", async () => {
    fetchMock.mockImplementation((url, options) =>
      Promise.resolve(
        options?.method === "POST"
          ? streamResponse([sse("done", {})])
          : runResponse({ review: null, paused: false, done: true }),
      ),
    );
    const { result } = renderHook(() => useDefinitionRun());
    await act(async () => {
      await result.current.reconnect("run-1");
    });

    await act(async () => {
      await result.current.resume("edit", { cards: [{ title: "Mine" }] });
    });

    const post = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
    expect(post[0]).toBe("/api/orchestrator/definition/runs/run-1/resume");
    expect(JSON.parse(post[1].body)).toEqual({ action: "edit", cards: [{ title: "Mine" }] });
    await waitFor(() => expect(result.current.review).toBe(null));
  });

  it("reports a rejected request as an error event", async () => {
    fetchMock.mockResolvedValue(new Response("", { status: 409, statusText: "Conflict" }));
    const onEvent = vi.fn();
    const { result } = renderHook(() => useDefinitionRun({ onEvent }));
    await act(async () => {
      await result.current.reconnect("run-1");
      await result.current.resume("approve");
    });
    expect(onEvent).toHaveBeenCalledWith(
      expect.objectContaining({ type: "error" }),
    );
    expect(result.current.running).toBe(false);
  });
});

describe("useDefinitionRun reconnect", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps reading a run that is still running until it stops for review", async () => {
    const reads = [
      { running: true, review: null, paused: false },
      { running: true, review: null, paused: false },
      { running: false, review: { stage: "objectives", reason: "review" }, paused: true },
    ];
    let call = 0;
    global.fetch = vi.fn(() =>
      Promise.resolve(runResponse(reads[Math.min(call++, reads.length - 1)])),
    );
    const { result } = renderHook(() => useDefinitionRun());

    await act(async () => {
      await result.current.reconnect("run-1", 10);
    });
    expect(result.current.running).toBe(true);

    await waitFor(() =>
      expect(result.current.review).toEqual({ stage: "objectives", reason: "review" }),
    );
    expect(result.current.running).toBe(false);
    expect(global.fetch).toHaveBeenCalledTimes(3);
  });

  it("reports a stopped run and recovers it", async () => {
    let current = { paused: false, review: null, interrupted: false, errored: true, error: "disk full" };
    const fetchMock = vi.fn((url, options) => {
      if (url.endsWith("/recover") && options?.method === "POST") {
        current = { interrupted: false, errored: false, error: null };
        return Promise.resolve(streamResponse([sse("interrupt", { stage: "objectives", reason: "review" })]));
      }
      return Promise.resolve(runResponse(current));
    });
    global.fetch = fetchMock;
    const { result } = renderHook(() => useDefinitionRun({}));

    await act(async () => {
      await result.current.reconnect("run-1");
    });
    expect(result.current.stopped).toEqual({ interrupted: false, errored: true, error: "disk full" });

    await act(async () => {
      await result.current.recover();
    });
    const [url] = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
    expect(url).toBe("/api/orchestrator/definition/runs/run-1/recover");
    expect(result.current.stopped).toBeNull();
    expect(result.current.review).toEqual({ stage: "objectives", reason: "review" });
  });
});
