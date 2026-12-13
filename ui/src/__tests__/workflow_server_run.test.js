// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { render, screen, fireEvent, act, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import WorkflowPage from "../pages/workflow";
import { initWorkflowState } from "../app/utils/_workflow_engine";
import { resetProjectWorkflow } from "../app/_local_store";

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
  useRouter: () => ({ pathname: "/workflow", push: vi.fn() }),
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
    { status: 200, headers: { "X-Run-Id": "run-1" } },
  );

// The workflow record the server holds while stage 1 waits for review.
const serverWorkflow = () => {
  const workflow = initWorkflowState({ id: "default", name: "Default" }, "Build a shop");
  workflow.status = "in-progress";
  workflow.runId = "run-1";
  workflow.stages[0] = {
    ...workflow.stages[0],
    status: "in-review",
    cards: [{ id: "c1", title: "Server Card", summary: "From the server run" }],
  };
  return workflow;
};

describe("Workflow page with AGENTS_DEFINITION", () => {
  let fetchMock;

  beforeEach(() => {
    localStorage.clear();
    resetProjectWorkflow("default");
    fetchMock = vi.fn((url, options = {}) => {
      if (url === "/api/orchestrator/definition/runs" || url.endsWith("/resume")) {
        return Promise.resolve(
          streamResponse(
            sse("stage_started", { stage: "project-objectives" }) +
              sse("stage_cards", { stage: "project-objectives", cards: [{ title: "Server Card" }] }) +
              sse("interrupt", { stage: "project-objectives", reason: "review" }),
          ),
        );
      }
      if (url.startsWith("/api/orchestrator/definition/runs/")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              runId: "run-1",
              workflow: serverWorkflow(),
              paused: true,
              review: { stage: "project-objectives", reason: "review" },
              running: false,
              done: false,
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("{}", { status: 200 })); // project sync calls
    });
    global.fetch = fetchMock;
  });

  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  const posts = (suffix) =>
    fetchMock.mock.calls.filter(
      ([url, options]) => url.endsWith(suffix) && options?.method === "POST",
    );

  it("starts a server run and shows the cards it produced", async () => {
    await act(async () => {
      render(
        <WorkflowPage
          prompts={[]}
          contexts={[]}
          featureToggleConfig={{ AGENTS_DEFINITION: true }}
        />,
      );
    });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Start Automated Workflow/i }));
    });

    const [[, options]] = posts("/api/orchestrator/definition/runs");
    const body = JSON.parse(options.body);
    expect(body.stage_keys).toHaveLength(15);
    expect(body.auto_pilot).toBe(false);
    expect(body.brief).toMatch(/order checkout/);
    await waitFor(() =>
      expect(screen.getByDisplayValue("Server Card")).toBeInTheDocument(),
    );
    // the browser loop did not run
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/prompt")).toBe(false);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Approve & Proceed/i }));
    });
    const [[, resume]] = posts("/runs/run-1/resume");
    expect(JSON.parse(resume.body)).toEqual({ action: "approve" });
  });

  it("sends edited cards when the stage is approved", async () => {
    await act(async () => {
      render(
        <WorkflowPage
          prompts={[]}
          contexts={[]}
          featureToggleConfig={{ AGENTS_DEFINITION: true }}
        />,
      );
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Start Automated Workflow/i }));
    });
    await waitFor(() => screen.getByDisplayValue("Server Card"));

    fireEvent.change(screen.getByDisplayValue("Server Card"), {
      target: { value: "Edited Card" },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Approve & Proceed/i }));
    });

    const [[, resume]] = posts("/runs/run-1/resume");
    const decision = JSON.parse(resume.body);
    expect(decision.action).toBe("edit");
    expect(decision.cards[0].title).toBe("Edited Card");
  });

  it("picks a saved server run up again after a reload", async () => {
    localStorage.setItem("workflow", JSON.stringify(serverWorkflow()));
    await act(async () => {
      render(
        <WorkflowPage
          prompts={[]}
          contexts={[]}
          featureToggleConfig={{ AGENTS_DEFINITION: true }}
        />,
      );
    });
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) => url === "/api/orchestrator/definition/runs/run-1"),
      ).toBe(true),
    );
    expect(screen.getByDisplayValue("Server Card")).toBeInTheDocument();
  });

  it("offers Recover for an interrupted server run and continues it", async () => {
    let interrupted = true;
    fetchMock.mockImplementation((url, options = {}) => {
      if (url.endsWith("/recover") && options.method === "POST") {
        interrupted = false;
        return Promise.resolve(
          streamResponse(sse("interrupt", { stage: "project-objectives", reason: "review" })),
        );
      }
      if (url.startsWith("/api/orchestrator/definition/runs/")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              runId: "run-1",
              workflow: serverWorkflow(),
              paused: !interrupted,
              review: interrupted ? null : { stage: "project-objectives", reason: "review" },
              running: false,
              done: false,
              interrupted,
              errored: false,
              error: null,
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("{}", { status: 200 }));
    });
    localStorage.setItem("workflow", JSON.stringify(serverWorkflow()));
    await act(async () => {
      render(
        <WorkflowPage prompts={[]} contexts={[]} featureToggleConfig={{ AGENTS_DEFINITION: true }} />,
      );
    });
    await waitFor(() => expect(screen.getByText(/interrupted by a server restart/)).toBeInTheDocument());

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Recover/i }));
    });
    expect(posts("/runs/run-1/recover")).toHaveLength(1);
    await waitFor(() => expect(screen.queryByTestId("run-recovery-alert")).not.toBeInTheDocument());
  });
});
