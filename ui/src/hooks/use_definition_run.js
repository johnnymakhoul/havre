// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import { useCallback } from "react";
import useOrchestratorRun from "./use_orchestrator_run";

export { parseSSEBuffer } from "./use_orchestrator_run";
export const DEFINITION_ROUTE = "/api/orchestrator/definition";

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
  const run = useOrchestratorRun(DEFINITION_ROUTE, {
    onRun: (serverRun) => onWorkflow?.(serverRun.workflow, serverRun),
    onEvent,
  });
  const { start: startRun } = run;

  const start = useCallback(
    ({ projectId, brief, stageKeys, autoPilot = false, withSpecs = false }) =>
      startRun({
        project_id: projectId,
        brief,
        stage_keys: stageKeys,
        auto_pilot: autoPilot,
        with_specs: withSpecs,
      }),
    [startRun],
  );

  // resume(action, extra): approve | refine (instruction) | edit (cards) | skip
  return { ...run, start };
};

export default useDefinitionRun;
