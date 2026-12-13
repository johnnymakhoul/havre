// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { render, screen, fireEvent, act, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import HaivenPage from "../pages/haiven";
import DeliveryRunPanel from "../app/_delivery_run_panel";
import Sidebar from "../pages/_sidebar";
import { runLink, openLinkedRun } from "../app/_run_links";
import { addProject, getActiveProjectId } from "../app/_local_store";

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

vi.mock("next/router", () => ({
  useRouter: () => ({ pathname: "/haiven", push: vi.fn() }),
}));
vi.mock("react-toastify", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

const ON = { AGENTS_ORCHESTRATOR: true };
const sse = (type, data) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
const streamResponse = (text, threadId = "chat-1") =>
  new Response(
    new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(text));
        controller.close();
      },
    }),
    { status: 200, headers: { "X-Thread-Id": threadId } },
  );
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });

const APPROVAL = {
  action_requests: [{ name: "start_delivery", args: { project_id: "p1", max_concurrency: 3 } }],
  review_configs: [],
};
const RUN = { workflow: "delivery", runId: "run-7", projectId: "p1" };

describe("Haiven coordinator page", () => {
  let fetchMock;
  let turn;

  beforeEach(() => {
    localStorage.clear();
    turn = sse("todos", { todos: [{ content: "Preview the plan", status: "in_progress" }] }) +
      sse("step", { kind: "call", tool: "preview_delivery", args: "{}", subagent: false }) +
      sse("content", { text: "I will start " }) +
      sse("content", { text: "delivery." }) +
      sse("approval", APPROVAL) +
      sse("end", {});
    fetchMock = vi.fn((url) => {
      if (url === "/api/orchestrator/chat") return Promise.resolve(streamResponse(turn));
      if (url.endsWith("/resume")) {
        return Promise.resolve(streamResponse(sse("run", RUN) + sse("content", { text: "Started." }) + sse("end", {})));
      }
      if (url.startsWith("/api/orchestrator/delivery/runs/")) {
        return Promise.resolve(json({ runId: "run-7", paused: true, running: false, done: false }));
      }
      if (url.startsWith("/api/orchestrator/chat/")) {
        return Promise.resolve(
          json({
            threadId: "chat-1",
            messages: [{ role: "user", content: "earlier question" }, { role: "assistant", content: "earlier answer" }],
            todos: [],
            runs: [RUN],
            approval: null,
            answering: false,
          }),
        );
      }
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

  const send = async (text) => {
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: text } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Send/i }));
    });
  };

  it("streams the answer, the plan and the approval", async () => {
    await act(async () => {
      render(<HaivenPage featureToggleConfig={ON} />);
    });
    await send("build the shop");

    await waitFor(() => expect(screen.getByText("I will start delivery.")).toBeInTheDocument());
    expect(screen.getByText("Preview the plan")).toBeInTheDocument();
    expect(screen.getByText("preview_delivery")).toBeInTheDocument();
    expect(screen.getByText("Approval needed")).toBeInTheDocument();
    expect(JSON.parse(posts("/api/orchestrator/chat")[0][1].body)).toEqual({ message: "build the shop" });
    expect(localStorage.getItem("haiven_coordinator_thread")).toBe("chat-1");
  });

  it("approves and shows a card linking to the run", async () => {
    await act(async () => {
      render(<HaivenPage featureToggleConfig={ON} />);
    });
    await send("build");
    await waitFor(() => expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument());

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    });
    expect(posts("/api/orchestrator/chat/chat-1/resume")[0][1].body).toBe(JSON.stringify({ type: "approve" }));
    await waitFor(() => expect(screen.getByText("waiting for review")).toBeInTheDocument());
    const link = screen.getByRole("link", { name: /Tasks page/ });
    expect(link.getAttribute("href")).toContain("/tasks?project=p1&deliveryRun=run-7");
  });

  it("sends edited arguments and rejections", async () => {
    await act(async () => {
      render(<HaivenPage featureToggleConfig={ON} />);
    });
    await send("build");
    await waitFor(() => expect(screen.getByLabelText("Arguments")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Arguments"), {
      target: { value: JSON.stringify({ project_id: "p1", max_concurrency: 1 }) },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    });
    expect(JSON.parse(posts("/resume")[0][1].body)).toEqual({
      type: "edit",
      args: { project_id: "p1", max_concurrency: 1 },
    });

    turn = sse("approval", APPROVAL) + sse("end", {});
    await send("again");
    await waitFor(() => expect(screen.getByLabelText("Reason for rejecting")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Reason for rejecting"), { target: { value: "not yet" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    });
    expect(JSON.parse(posts("/resume")[1][1].body)).toEqual({ type: "reject", message: "not yet" });
  });

  it("reads the saved thread back after a reload", async () => {
    localStorage.setItem("haiven_coordinator_thread", "chat-1");
    await act(async () => {
      render(<HaivenPage featureToggleConfig={ON} />);
    });
    await waitFor(() => expect(screen.getByText("earlier answer")).toBeInTheDocument());
    expect(screen.getByTestId("run-card-run-7")).toBeInTheDocument();
  });

  it("is off without AGENTS_ORCHESTRATOR", async () => {
    await act(async () => {
      render(<HaivenPage featureToggleConfig={{}} />);
    });
    expect(screen.getByText(/not enabled/)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("Haiven coordinator navigation", () => {
  it("shows the navigation item only with AGENTS_ORCHESTRATOR", async () => {
    let view;
    await act(async () => {
      view = render(<Sidebar prompts={[]} featureToggleConfig={{}} />);
    });
    expect(screen.queryByText("Haiven Coordinator")).not.toBeInTheDocument();
    view.unmount();
    await act(async () => {
      render(<Sidebar prompts={[]} featureToggleConfig={ON} />);
    });
    expect(screen.getByText("Haiven Coordinator")).toBeInTheDocument();
  });
});

describe("Run links", () => {
  afterEach(() => {
    localStorage.clear();
    window.history.replaceState({}, "", "/");
  });

  it("builds links to the page holding the run", () => {
    expect(runLink({ workflow: "delivery", runId: "r1", projectId: "p1" })).toBe("/tasks?project=p1&deliveryRun=r1");
    expect(runLink({ workflow: "definition", runId: "r2", projectId: "p1" })).toBe(
      "/workflow?project=p1&definitionRun=r2",
    );
  });

  it("opens the linked run and switches to its project", () => {
    const project = addProject("Shop");
    window.history.replaceState({}, "", `/tasks?project=${project.id}&deliveryRun=r1`);
    expect(openLinkedRun("delivery")).toBe("r1");
    expect(getActiveProjectId()).toBe(project.id);
    expect(openLinkedRun("definition")).toBe(null);
  });

  it("the delivery panel opens the linked run instead of the saved one", async () => {
    localStorage.setItem("delivery_run_p1", "saved-run");
    const fetchMock = vi.fn((url) => {
      if (url.startsWith("/api/orchestrator/delivery/plan")) {
        return Promise.resolve(json({ projectId: "p1", waves: [], errors: [], warnings: [] }));
      }
      return Promise.resolve(json({ runId: "linked-run", projectId: "p1", waves: [], currentWave: 0, failed: [], paused: false, running: false, done: true }));
    });
    global.fetch = fetchMock;
    await act(async () => {
      render(<DeliveryRunPanel projectId="p1" linkedRunId="linked-run" />);
    });
    const runReads = fetchMock.mock.calls.map(([url]) => url).filter((url) => url.includes("/runs/"));
    expect(runReads).toContain("/api/orchestrator/delivery/runs/linked-run");
    expect(runReads).not.toContain("/api/orchestrator/delivery/runs/saved-run");
  });
});
