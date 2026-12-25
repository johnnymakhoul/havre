// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { act } from "react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import ProjectSelector from "../app/_project_selector";
import { addProject, getProjects } from "../app/_local_store";
import {
  cleanReferenceApps,
  referenceAppsError,
} from "../app/_reference_apps_editor";

const mockFeatures = (toggles) => {
  global.fetch = vi.fn().mockImplementation((url) =>
    Promise.resolve({
      ok: true,
      json: async () => (url === "/api/features" ? toggles : {}),
    }),
  );
};

const openSettings = async () => {
  await act(async () => {
    render(<ProjectSelector />);
  });
  await act(async () => {
    fireEvent.click(screen.getByTestId("edit-project-button"));
  });
};

describe("ProjectSelector reference apps", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    addProject("Retail", "", undefined, null);
  });

  it("hides the section when REFERENCE_APPS_ENABLED is off", async () => {
    mockFeatures({ REFERENCE_APPS_ENABLED: false });
    await openSettings();
    expect(
      screen.queryByTestId("reference-apps-section"),
    ).not.toBeInTheDocument();
  });

  it("adds a reference app, saves it and shows it on reopening", async () => {
    mockFeatures({ REFERENCE_APPS_ENABLED: true });
    await openSettings();
    await waitFor(() =>
      expect(screen.getByTestId("reference-apps-section")).toBeInTheDocument(),
    );

    await act(async () => {
      fireEvent.click(screen.getByTestId("add-reference-app-button"));
    });
    await act(async () => {
      fireEvent.change(screen.getByTestId("reference-app-name-0"), {
        target: { value: "api-ref" },
      });
      fireEvent.change(screen.getByTestId("reference-app-repo-url-0"), {
        target: { value: "https://github.com/acme/api-ref" },
      });
      fireEvent.change(screen.getByTestId("reference-app-conventions-0"), {
        target: { value: "CONVENTIONS.md" },
      });
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Save Changes" }));
    });

    const saved = getProjects().find((p) => p.name === "Retail");
    expect(saved.referenceApps).toEqual([
      {
        name: "api-ref",
        repoUrl: "https://github.com/acme/api-ref",
        runtime: "node",
        conventionsPath: "CONVENTIONS.md",
      },
    ]);
    const put = global.fetch.mock.calls.find(
      ([url, opts]) =>
        url.startsWith("/api/projects/project-") && opts?.method === "PUT",
    );
    expect(JSON.parse(put[1].body).referenceApps[0].name).toBe("api-ref");

    await act(async () => {
      fireEvent.click(screen.getByTestId("edit-project-button"));
    });
    expect(screen.getByTestId("reference-app-name-0")).toHaveValue("api-ref");
  });
});

describe("reference app helpers", () => {
  it("drops empty rows and trims fields", () => {
    expect(
      cleanReferenceApps([
        {
          name: " a ",
          repoUrl: " u ",
          runtime: "node",
          tags: [" x ", ""],
          ref: "",
        },
        { name: "", repoUrl: "", runtime: "node" },
      ]),
    ).toEqual([{ name: "a", repoUrl: "u", runtime: "node", tags: ["x"] }]);
  });

  it("reports missing fields and duplicate names", () => {
    expect(
      referenceAppsError([{ name: "a", repoUrl: "", runtime: "node" }]),
    ).toMatch(/needs a name/);
    const app = { name: "a", repoUrl: "u", runtime: "node" };
    expect(referenceAppsError([app, app])).toMatch(/used twice/);
    expect(referenceAppsError([app])).toBeNull();
  });
});
