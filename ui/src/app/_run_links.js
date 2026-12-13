// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { getActiveProjectId, getProjects, setActiveProject } from "./_local_store";

/*
 Links to an orchestrated run on the page that holds its review gates:
   delivery   -> /tasks?project=<id>&deliveryRun=<runId>
   definition -> /workflow?project=<id>&definitionRun=<runId>
 The Haiven chat links its runs this way; the pages open the linked run.
*/
export const RUN_PARAMS = { delivery: "deliveryRun", definition: "definitionRun" };
const RUN_PAGES = { delivery: "/tasks", definition: "/workflow" };

export const runLink = ({ workflow, runId, projectId }) => {
  const params = new URLSearchParams();
  if (projectId) params.set("project", projectId);
  params.set(RUN_PARAMS[workflow], runId);
  return `${RUN_PAGES[workflow]}?${params.toString()}`;
};

// The run id the page's URL links to (null when none), after switching to the
// linked project if it is a known one.
export const openLinkedRun = (workflow) => {
  if (typeof window === "undefined") return null;
  const params = new URLSearchParams(window.location.search);
  const runId = params.get(RUN_PARAMS[workflow]);
  const projectId = params.get("project");
  if (
    runId &&
    projectId &&
    projectId !== getActiveProjectId() &&
    getProjects().some((project) => project.id === projectId)
  ) {
    setActiveProject(projectId);
  }
  return runId;
};
