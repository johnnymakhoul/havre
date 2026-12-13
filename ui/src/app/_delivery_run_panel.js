// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import React, { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Collapse, InputNumber, Space, Tag } from "antd";
import { toast } from "react-toastify";
import useOrchestratorRun from "../hooks/use_orchestrator_run";
import RunRecoveryAlert from "./_run_recovery_alert";

export const DELIVERY_ROUTE = "/api/orchestrator/delivery";
const MAX_LOG_CHARS = 20000;

const runStorageKey = (projectId) => `delivery_run_${projectId || "default"}`;

const readSavedRun = (projectId) => {
  try {
    return localStorage.getItem(runStorageKey(projectId));
  } catch (e) {
    return null;
  }
};

const saveRun = (projectId, runId) => {
  try {
    if (runId) localStorage.setItem(runStorageKey(projectId), runId);
    else localStorage.removeItem(runStorageKey(projectId));
  } catch (e) {
    // the run still works; only reconnecting after a reload is lost
  }
};

const STATE_COLORS = {
  succeeded: "green",
  failed: "red",
  running: "blue",
  skipped: "default",
  pending: "default",
};

/*
 Delivery in waves on the server (AGENTS_DELIVERY): preview the waves the
 project's open tasks fall into, run them (each wave's tasks in parallel), and
 at each wave's gate review and merge its pull requests before continuing.

 onTasksChanged(): called when tasks may have changed on the server
 linkedRunId: a run to open instead of the one saved for the project (a link
              from the Haiven chat)
*/
const DeliveryRunPanel = ({ projectId, onTasksChanged, linkedRunId = null }) => {
  const [plan, setPlan] = useState(null);
  const [run, setRun] = useState(null);
  const [logs, setLogs] = useState({});
  const [maxConcurrency, setMaxConcurrency] = useState(3);
  const [agentMinutes, setAgentMinutes] = useState(45); // per coding-agent pass

  const delivery = useOrchestratorRun(DELIVERY_ROUTE, {
    onRun: (serverRun) => setRun(serverRun),
    onEvent: ({ type, data }) => {
      if (type === "task_log") {
        setLogs((previous) => ({
          ...previous,
          [data.task_id]: ((previous[data.task_id] || "") + data.line).slice(-MAX_LOG_CHARS),
        }));
        return;
      }
      if (type === "error") toast.error(data.message || "Delivery run failed");
      if (type === "done") toast.success("All waves delivered.");
      onTasksChanged?.();
    },
  });
  const { reconnect, forget } = delivery;

  const loadPlan = useCallback(async () => {
    try {
      const response = await fetch(
        `${DELIVERY_ROUTE}/plan?project_id=${encodeURIComponent(projectId || "")}`,
        { credentials: "include" },
      );
      if (response.ok) setPlan(await response.json());
    } catch (e) {
      toast.error("Could not plan the waves");
    }
  }, [projectId]);

  useEffect(() => {
    setRun(null);
    setLogs({});
    const savedRunId = linkedRunId || readSavedRun(projectId);
    if (savedRunId) reconnect(savedRunId);
    else forget();
    loadPlan();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, linkedRunId]);

  useEffect(() => {
    if (delivery.runId) saveRun(projectId, delivery.runId);
  }, [delivery.runId, projectId]);

  const handleStart = async () => {
    setLogs({});
    await delivery.start({
      project_id: projectId,
      max_concurrency: maxConcurrency,
      agent_timeout_seconds: agentMinutes * 60,
    });
    loadPlan();
  };

  const handleResume = async (action) => {
    await delivery.resume(action);
    loadPlan();
  };

  const handleRecover = async () => {
    await delivery.recover();
    loadPlan();
  };

  const handleClear = () => {
    saveRun(projectId, null);
    forget();
    setRun(null);
    setLogs({});
    loadPlan();
  };

  const review = delivery.review || run?.review;
  const hasRun = Boolean(run);
  const planOk = plan && plan.errors.length === 0 && plan.waves.length > 0;
  const waves = hasRun
    ? run.waves
    : (plan?.waves || []).map((wave) => wave.map((task) => ({ ...task, state: "pending" })));

  return (
    <Card
      title="Deliver in waves"
      size="small"
      style={{ marginBottom: 16 }}
      data-testid="delivery-run-panel"
      extra={
        <Space>
          <span style={{ fontSize: 12 }}>Parallel tasks</span>
          <InputNumber
            min={1}
            max={10}
            size="small"
            value={maxConcurrency}
            onChange={(value) => setMaxConcurrency(value || 1)}
            disabled={delivery.running}
          />
          <span style={{ fontSize: 12 }}>Agent minutes</span>
          <InputNumber
            min={5}
            max={120}
            size="small"
            value={agentMinutes}
            onChange={(value) => setAgentMinutes(value || 5)}
            disabled={delivery.running}
          />
          <Button size="small" onClick={loadPlan} disabled={delivery.running}>
            Preview waves
          </Button>
          <Button
            type="primary"
            size="small"
            onClick={handleStart}
            disabled={!planOk || delivery.running || Boolean(review)}
            loading={delivery.running && !hasRun}
          >
            Run all waves
          </Button>
          {hasRun && !delivery.running && (run.done || !review) && (
            <Button size="small" onClick={handleClear}>
              Clear run
            </Button>
          )}
        </Space>
      }
    >
      {plan?.errors?.length > 0 && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message="The waves can't be planned"
          description={plan.errors.map((error) => (
            <div key={error}>{error}</div>
          ))}
        />
      )}
      {plan?.warnings?.length > 0 && !hasRun && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={plan.warnings.map((warning) => (
            <div key={warning}>{warning}</div>
          ))}
        />
      )}
      {plan && planOk === false && plan.errors.length === 0 && !hasRun && (
        <div style={{ color: "#64748b" }}>No open tasks to deliver.</div>
      )}

      <RunRecoveryAlert
        stopped={delivery.stopped}
        running={delivery.running}
        onRecover={handleRecover}
        what="delivery run"
      />

      {review && (
        <Alert
          type={review.failed?.length ? "warning" : "info"}
          showIcon
          style={{ marginBottom: 12 }}
          message={
            review.failed?.length
              ? `Wave ${review.wave} of ${review.waves}: ${review.failed.length} task(s) failed`
              : `Wave ${review.wave} of ${review.waves} is ready for review`
          }
          description={
            <div>
              {review.pull_requests?.length > 0 && (
                <div style={{ marginBottom: 8 }}>
                  Review and merge these pull requests before continuing, so the next wave
                  builds on them:
                  <ul style={{ margin: "4px 0" }}>
                    {review.pull_requests.map((url) => (
                      <li key={url}>
                        <a href={url} target="_blank" rel="noreferrer">
                          {url}
                        </a>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <Space>
                <Button type="primary" size="small" onClick={() => handleResume("continue")}>
                  {review.more_waves ? `Merged, start wave ${review.wave + 1}` : "Finish"}
                </Button>
                {review.failed?.length > 0 && (
                  <Button size="small" onClick={() => handleResume("retry")}>
                    Retry failed
                  </Button>
                )}
                <Button size="small" danger onClick={() => handleResume("stop")}>
                  Stop
                </Button>
              </Space>
            </div>
          }
        />
      )}

      {waves.map((wave, index) => (
        <div key={`wave-${index}`} style={{ marginBottom: 8 }}>
          <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 4 }}>
            Wave {index + 1}
            {hasRun && run.currentWave === index + 1 && delivery.running ? " (running)" : ""}
          </div>
          <Collapse
            size="small"
            items={wave.map((task) => ({
              key: task.id,
              label: (
                <Space>
                  <Tag color={STATE_COLORS[task.state] || "default"}>{task.state}</Tag>
                  <span>{task.label || task.title}</span>
                  {task.outcome?.pr_url && (
                    <a href={task.outcome.pr_url} target="_blank" rel="noreferrer">
                      pull request
                    </a>
                  )}
                </Space>
              ),
              children: (
                <pre style={{ maxHeight: 240, overflow: "auto", fontSize: 11, margin: 0 }}>
                  {logs[task.id] || task.outcome?.error || "No output yet."}
                </pre>
              ),
            }))}
          />
        </div>
      ))}
    </Card>
  );
};

export default DeliveryRunPanel;
