// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { render, screen, fireEvent, act, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import DeliveryRunPanel from "../app/_delivery_run_panel";
import TasksPage from "../pages/tasks";

window.matchMedia =
  window.matchMedia ||
  function () {
    return {
      matches: false,
      addListener: function () {},
      removeListener: function () {},
      addEventListener: function () {},
      removeEventListener: function () {},
      dispatchEvent: function () {},
    };
  };

vi.mock("next/navigation", () => ({
  useSearchParams: () => ({ get: vi.fn() }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("next/router", () => ({
  useRouter: () => ({ pathname: "/tasks", push: vi.fn() }),
}));
vi.mock("react-toastify", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

const sse = (type, data) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;

const streamResponse = (text) =>
  new Response(
    new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(text));
        controller.close();
      },
    }),
    { status: 200, headers: { "X-Run-Id": "run-9" } },
  );

const json = (body, status = 200) => new Response(JSON.stringify(body), { status });

const row = (id, label, extra = {}) => ({ id, label, title: label, wbsCode: "", dependencies: [], status: "backlog", ...extra });

const PLAN = {
  projectId: "p1",
  waves: [[row("t-1", "1 Database")], [row("t-2", "2 API"), row("t-3", "3 UI")]],
  errors: [],
  warnings: [],
};

const GATE = {
  wave: 1,
  waves: 2,
  results: [{ task_id: "t-1", success: true, pr_url: "https://github.com/o/r/pull/1" }],
  pull_requests: ["https://github.com/o/r/pull/1"],
  failed: [],
  more_waves: true,
};

const RUN = {
  runId: "run-9",
  projectId: "p1",
  waves: [
    [{ ...row("t-1", "1 Database"), state: "succeeded", outcome: { pr_url: "https://github.com/o/r/pull/1" } }],
    [{ ...row("t-2", "2 API"), state: "pending", outcome: null }, { ...row("t-3", "3 UI"), state: "pending", outcome: null }],
  ],
  currentWave: 1,
  failed: [],
  paused: true,
  review: GATE,
  running: false,
  done: false,
};

describe("DeliveryRunPanel", () => {
  let fetchMock;

  beforeEach(() => {
    localStorage.clear();
    fetchMock = vi.fn((url, options = {}) => {
      if (url.startsWith("/api/orchestrator/delivery/plan")) return Promise.resolve(json(PLAN));
      if (url === "/api/orchestrator/delivery/runs" || url.endsWith("/resume")) {
        return Promise.resolve(
          streamResponse(
            sse("wave_started", { wave: 1, task_ids: ["t-1"] }) +
              sse("task_started", { task_id: "t-1" }) +
              sse("task_log", { task_id: "t-1", line: "npm test ok\n" }) +
              sse("task_finished", { task_id: "t-1", outcome: { success: true } }) +
              sse("interrupt", GATE),
          ),
        );
      }
      if (url.startsWith("/api/orchestrator/delivery/runs/")) return Promise.resolve(json(RUN));
      return Promise.resolve(json([]));
    });
    global.fetch = fetchMock;
  });

  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  const posts = (suffix) =>
    fetchMock.mock.calls.filter(([url, options]) => url.endsWith(suffix) && options?.method === "POST");

  it("previews the waves before running", async () => {
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" />);
    });
    await waitFor(() => expect(screen.getByText("3 UI")).toBeInTheDocument());
    expect(screen.getByText("Wave 1")).toBeInTheDocument();
    expect(screen.getByText("Wave 2")).toBeInTheDocument();
    expect(posts("/runs")).toHaveLength(0);
  });

  it("shows plan errors and does not allow running", async () => {
    fetchMock.mockImplementation((url) =>
      Promise.resolve(json({ ...PLAN, waves: [], errors: ["2 API depends on unknown task '9.9'"] })),
    );
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" />);
    });
    await waitFor(() => expect(screen.getByText(/unknown task '9.9'/)).toBeInTheDocument());
    expect(screen.getByRole("button", { name: /Run all waves/i })).toBeDisabled();
  });

  it("runs the waves and shows the gate with the pull requests to merge", async () => {
    const onTasksChanged = vi.fn();
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" onTasksChanged={onTasksChanged} />);
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /Run all waves/i })).toBeEnabled());

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Run all waves/i }));
    });

    const [[, start]] = posts("/api/orchestrator/delivery/runs");
    expect(JSON.parse(start.body)).toEqual({
      project_id: "p1",
      max_concurrency: 3,
      agent_timeout_seconds: 2700,
    });
    await waitFor(() => expect(screen.getByText(/Wave 1 of 2 is ready for review/)).toBeInTheDocument());
    expect(screen.getAllByText("https://github.com/o/r/pull/1")[0].closest("a")).toHaveAttribute(
      "href",
      "https://github.com/o/r/pull/1",
    );
    expect(onTasksChanged).toHaveBeenCalled();
    expect(localStorage.getItem("delivery_run_p1")).toBe("run-9");

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Merged, start wave 2/i }));
    });
    const [[, resume]] = posts("/runs/run-9/resume");
    expect(JSON.parse(resume.body)).toEqual({ action: "continue" });
  });

  it("offers retry when tasks failed", async () => {
    const failedGate = { ...GATE, failed: ["t-1"], pull_requests: [] };
    fetchMock.mockImplementation((url) => {
      if (url.startsWith("/api/orchestrator/delivery/plan")) return Promise.resolve(json(PLAN));
      if (url.startsWith("/api/orchestrator/delivery/runs/") && !url.endsWith("/resume")) {
        return Promise.resolve(json({ ...RUN, review: failedGate, failed: ["t-1"] }));
      }
      return Promise.resolve(streamResponse(sse("interrupt", failedGate)));
    });
    localStorage.setItem("delivery_run_p1", "run-9");
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" />);
    });
    await waitFor(() => expect(screen.getByText(/1 task\(s\) failed/)).toBeInTheDocument());

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Retry failed/i }));
    });
    const [[, resume]] = posts("/runs/run-9/resume");
    expect(JSON.parse(resume.body)).toEqual({ action: "retry" });
  });
});

describe("DeliveryRunPanel recovery", () => {
  const STOPPED = { ...RUN, paused: false, review: null, interrupted: true, errored: false, error: null };
  let fetchMock;
  let current;

  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem("delivery_run_p1", "run-9");
    current = STOPPED;
    fetchMock = vi.fn((url) => {
      if (url.startsWith("/api/orchestrator/delivery/plan")) return Promise.resolve(json(PLAN));
      if (url.endsWith("/recover")) {
        current = { ...RUN, interrupted: false, errored: false, error: null };
        return Promise.resolve(streamResponse(sse("task_started", { task_id: "t-3" }) + sse("interrupt", GATE)));
      }
      if (url.startsWith("/api/orchestrator/delivery/runs/")) return Promise.resolve(json(current));
      return Promise.resolve(json([]));
    });
    global.fetch = fetchMock;
  });

  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("offers Recover for an interrupted run and continues it", async () => {
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" />);
    });
    await waitFor(() => expect(screen.getByText(/interrupted by a server restart/)).toBeInTheDocument());

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Recover/i }));
    });
    const recovers = fetchMock.mock.calls.filter(
      ([url, options]) => url === "/api/orchestrator/delivery/runs/run-9/recover" && options?.method === "POST",
    );
    expect(recovers).toHaveLength(1);
    await waitFor(() => expect(screen.getByText(/Wave 1 of 2 is ready for review/)).toBeInTheDocument());
    expect(screen.queryByTestId("run-recovery-alert")).not.toBeInTheDocument();
  });

  it("shows the error of an errored run", async () => {
    current = { ...STOPPED, interrupted: false, errored: true, error: "tasks unreadable" };
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" />);
    });
    await waitFor(() => expect(screen.getByText(/stopped on an error/)).toBeInTheDocument());
    expect(screen.getByText("tasks unreadable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Recover/i })).toBeInTheDocument();
  });

  it("offers no Recover for a paused run", async () => {
    current = RUN;
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" />);
    });
    await waitFor(() => expect(screen.getByText(/Wave 1 of 2 is ready for review/)).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /Recover/i })).not.toBeInTheDocument();
  });
});

describe("Tasks page delivery toggle", () => {
  beforeEach(() => {
    localStorage.clear();
    global.fetch = vi.fn(() => Promise.resolve(json(PLAN)));
  });

  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("shows the delivery panel only with AGENTS_DELIVERY", async () => {
    let view;
    await act(async () => {
      view = render(<TasksPage featureToggleConfig={{}} />);
    });
    expect(screen.queryByTestId("delivery-run-panel")).not.toBeInTheDocument();
    view.unmount();

    await act(async () => {
      render(<TasksPage featureToggleConfig={{ AGENTS_DELIVERY: true }} />);
    });
    expect(screen.getByTestId("delivery-run-panel")).toBeInTheDocument();
  });
});
