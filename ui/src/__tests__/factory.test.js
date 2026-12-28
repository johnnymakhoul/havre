// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FactoryPage from "../pages/factory";
import Sidebar from "../pages/_sidebar";

window.matchMedia =
  window.matchMedia ||
  (() => ({
    matches: false,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
  }));

vi.mock("next/router", () => ({
  useRouter: () => ({ pathname: "/factory", push: vi.fn() }),
}));

const ON = { AGENTS_FACTORY: true };
const request = (fields) => ({
  id: "r1",
  state: "open",
  kind: "bug",
  title: "Login fails",
  summary: "It shows error 500",
  question: null,
  conversationUrl: "https://discord.com/c/1",
  issueNumber: 7,
  issueUrl: "https://github.com/acme/shop/issues/7",
  prUrl: null,
  error: null,
  createdAt: 1800000000,
  changedAt: 1800000100,
  ...fields,
});
const overview = (fields) => ({
  mode: "live",
  repo: "acme/shop",
  problems: [],
  discordConnected: true,
  limits: { issues: { used: 2, max: 10 }, builds: { used: 1, max: 5 } },
  failedEvaluations: [],
  requests: [request()],
  ...fields,
});

const show = async (answer, status = 200) => {
  global.fetch = vi.fn(() =>
    Promise.resolve(new Response(JSON.stringify(answer), { status })),
  );
  let page;
  await act(async () => {
    page = render(<FactoryPage featureToggleConfig={ON} />);
  });
  return page;
};
const expand = () =>
  fireEvent.click(screen.getByRole("button", { name: /expand row/i }));

describe("Factory page", () => {
  afterEach(() => vi.useRealTimers());

  it("lists requests with their status and links", async () => {
    await show(
      overview({
        requests: [
          request({
            state: "done",
            prUrl: "https://github.com/acme/shop/pull/8",
          }),
        ],
      }),
    );
    expect(screen.getByText("Login fails")).toBeInTheDocument();
    expect(screen.getByText("Pull request opened")).toBeInTheDocument();
    for (const [name, url] of [
      ["Conversation", "https://discord.com/c/1"],
      ["Issue #7", "https://github.com/acme/shop/issues/7"],
      ["Pull request", "https://github.com/acme/shop/pull/8"],
    ]) {
      expect(screen.getByRole("link", { name })).toHaveAttribute("href", url);
      expect(screen.getByRole("link", { name })).toHaveAttribute(
        "rel",
        "noopener noreferrer",
      );
    }
    expect(
      screen.getByText(/2 of 10 issues, 1 of 5 builds/),
    ).toBeInTheDocument();
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.getByText("Discord connected")).toBeInTheDocument();
  });

  it("shows why a build failed", async () => {
    await show(
      overview({
        requests: [
          request({ state: "failed", error: "the tests still failed" }),
        ],
      }),
    );
    expect(screen.getByText("Build failed")).toBeInTheDocument();
    expect(screen.getByText("the tests still failed")).toBeInTheDocument();
  });

  it("says in watch mode what would have happened", async () => {
    const watched = { state: "watched", issueNumber: null, issueUrl: null };
    await show(
      overview({
        mode: "watch",
        requests: [
          request(watched),
          request({ ...watched, id: "r2", question: "Where?" }),
          request({
            ...watched,
            id: "r3",
            issueUrl: "https://discord.com/c/0",
          }),
        ],
      }),
    );
    expect(screen.getByText("Watch mode")).toBeInTheDocument();
    expect(
      screen.getByText(/writes nothing to Discord or GitHub/),
    ).toBeInTheDocument();
    expect(screen.getByText("Would create")).toBeInTheDocument();
    expect(screen.getByText("Would ask a question")).toBeInTheDocument();
    expect(screen.getByText("Would link a known request")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Known request" }),
    ).toBeInTheDocument();
  });

  it("shows the issue text and the question of a request", async () => {
    await show(
      overview({
        requests: [
          request({
            summary: "It fails\n\n### Steps\n\n1. Log in",
            question: "Where?",
          }),
        ],
      }),
    );
    expand();
    expect(screen.getByRole("heading", { name: "Steps" })).toBeInTheDocument();
    expect(screen.getByText("Where?")).toBeInTheDocument();
  });

  it("shows scripts and links from a chat as text", async () => {
    const script =
      "<script>window.hacked = true</script><img src=x onerror=alert(1)>";
    const { container } = await show(
      overview({
        requests: [
          request({
            title: script,
            summary: script,
            conversationUrl: "javascript:alert(1)",
          }),
        ],
      }),
    );
    expand();
    expect(screen.getAllByText(/window.hacked = true/).length).toBe(2);
    expect(container.querySelector("script, img")).toBeNull();
    expect(screen.queryByRole("link", { name: "Conversation" })).toBeNull();
    expect(window.hacked).toBeUndefined();
  });

  it("names connection problems and skipped conversations", async () => {
    await show(
      overview({
        discordConnected: false,
        problems: ["The bot's Message Content Intent is off"],
        failedEvaluations: [
          { error: "The model's answer was not usable", at: 1800000000 },
        ],
        requests: [],
      }),
    );
    expect(screen.getByText("Discord not connected")).toBeInTheDocument();
    expect(
      screen.getByText("The bot's Message Content Intent is off"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/The model's answer was not usable/),
    ).toBeInTheDocument();
    expect(screen.getByText("No requests found yet")).toBeInTheDocument();
  });

  it("says when the status cannot be loaded, and recovers", async () => {
    vi.useFakeTimers();
    await show({}, 500);
    expect(
      screen.getByText("The factory's status could not be loaded."),
    ).toBeInTheDocument();
    global.fetch = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify(overview()))),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(
      screen.queryByText("The factory's status could not be loaded."),
    ).toBeNull();
    expect(screen.getByText("Login fails")).toBeInTheDocument();
  });

  it("offers no way to approve, reject or build", async () => {
    await show(overview());
    const names = screen
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label") || button.textContent);
    expect(names.sort()).toEqual(["Expand row", "Refresh"]);
  });

  it("does nothing when it is off", async () => {
    global.fetch = vi.fn();
    render(<FactoryPage featureToggleConfig={{}} />);
    expect(screen.getByText("The factory is not enabled.")).toBeInTheDocument();
    expect(global.fetch).not.toHaveBeenCalled();
  });
});

describe("Factory navigation", () => {
  beforeEach(() => localStorage.clear());

  it("appears only when the factory is on", () => {
    const { rerender } = render(
      <Sidebar prompts={[]} featureToggleConfig={ON} />,
    );
    expect(screen.getByRole("link", { name: "Factory" })).toHaveAttribute(
      "href",
      "/factory",
    );
    rerender(<Sidebar prompts={[]} featureToggleConfig={{}} />);
    expect(screen.queryByRole("link", { name: "Factory" })).toBeNull();
  });
});
