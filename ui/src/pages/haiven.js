// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Alert, Button, Card, Empty, Input, Space, Tag, Typography } from "antd";
import { toast } from "react-toastify";
import MarkdownRenderer from "../app/_markdown_renderer";
import { runLink } from "../app/_run_links";
import useHaivenChat from "../hooks/use_haiven_chat";

const THREAD_KEY = "haiven_coordinator_thread";
const WORKFLOW_LABELS = { definition: "Project Definition", delivery: "Delivery in waves" };
const TODO_COLORS = { completed: "green", in_progress: "blue", pending: "default" };

const readThread = () => {
  try {
    return localStorage.getItem(THREAD_KEY);
  } catch (e) {
    return null;
  }
};

const saveThread = (id) => {
  try {
    if (id) localStorage.setItem(THREAD_KEY, id);
    else localStorage.removeItem(THREAD_KEY);
  } catch (e) {
    // reloading the thread is lost, the chat still works
  }
};

const runStatus = (run) => {
  if (!run) return "…";
  if (run.done) return "finished";
  if (run.paused) return "waiting for review";
  if (run.running) return "running";
  return "stopped";
};

export const RunCard = ({ run }) => {
  const [serverRun, setServerRun] = useState(null);

  const refresh = useCallback(async () => {
    try {
      const response = await fetch(
        `/api/orchestrator/${run.workflow}/runs/${encodeURIComponent(run.runId)}`,
        { credentials: "include" },
      );
      if (response.ok) setServerRun(await response.json());
    } catch (e) {
      // the link still works
    }
  }, [run.workflow, run.runId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  return (
    <Card size="small" data-testid={`run-card-${run.runId}`}>
      <Space direction="vertical" size={2}>
        <Typography.Text strong>{WORKFLOW_LABELS[run.workflow] || run.workflow}</Typography.Text>
        <Tag>{runStatus(serverRun)}</Tag>
        <Space>
          <Link href={runLink(run)}>Open {run.workflow === "delivery" ? "on the Tasks page" : "on the Workflow page"}</Link>
          <Button size="small" type="link" onClick={refresh}>
            Refresh
          </Button>
        </Space>
      </Space>
    </Card>
  );
};

export const ApprovalCard = ({ approval, onDecide, disabled }) => {
  const requests = approval?.action_requests || [];
  const [argsText, setArgsText] = useState(() => JSON.stringify(requests[0]?.args || {}, null, 2));
  const [rejection, setRejection] = useState("");

  const handleEdit = () => {
    let args;
    try {
      args = JSON.parse(argsText);
    } catch (e) {
      toast.error("The arguments are not valid JSON");
      return;
    }
    onDecide("edit", { args });
  };

  return (
    <Alert
      type="warning"
      message="Approval needed"
      description={
        <Space direction="vertical" style={{ width: "100%" }}>
          {requests.map((request, index) => (
            <Typography.Text key={index}>
              Start <strong>{request.name}</strong>
            </Typography.Text>
          ))}
          {requests.length === 1 && (
            <Input.TextArea
              aria-label="Arguments"
              value={argsText}
              onChange={(event) => setArgsText(event.target.value)}
              autoSize={{ minRows: 3, maxRows: 10 }}
            />
          )}
          <Input
            aria-label="Reason for rejecting"
            placeholder="Why not (optional, for Reject)"
            value={rejection}
            onChange={(event) => setRejection(event.target.value)}
          />
          <Space>
            <Button type="primary" disabled={disabled} onClick={() => onDecide("approve")}>
              Approve
            </Button>
            {requests.length === 1 && (
              <Button disabled={disabled} onClick={handleEdit}>
                Edit
              </Button>
            )}
            <Button
              danger
              disabled={disabled}
              onClick={() => onDecide("reject", rejection.trim() ? { message: rejection.trim() } : {})}
            >
              Reject
            </Button>
          </Space>
        </Space>
      }
    />
  );
};

/*
 The Haiven coordinator (AGENTS_ORCHESTRATOR): a chat where a coordinator
 agent plans the work, researches, and starts and watches the Project
 Definition and Delivery workflows. Starting a workflow waits for approval
 here; a run's review gates stay on its own page, linked from its card.
*/
const HaivenPage = ({ featureToggleConfig = {} }) => {
  const [input, setInput] = useState("");
  const chat = useHaivenChat({ onError: (message) => toast.error(message) });
  const { load, threadId } = chat;
  const enabled = featureToggleConfig.AGENTS_ORCHESTRATOR === true;

  useEffect(() => {
    if (!enabled) return;
    const saved = readThread();
    if (saved) load(saved);
  }, [enabled, load]);

  useEffect(() => {
    if (threadId) saveThread(threadId);
  }, [threadId]);

  if (!enabled) {
    return <Empty description="The Haiven coordinator is not enabled." />;
  }

  const handleSend = async () => {
    const text = input.trim();
    if (!text || chat.answering) return;
    setInput("");
    await chat.send(text);
  };

  const handleNewChat = () => {
    saveThread(null);
    chat.reset();
  };

  const toolSteps = chat.steps.filter((step) => step.kind === "call").slice(-8);

  return (
    <div style={{ display: "flex", gap: 16, padding: 16, height: "100%" }}>
      <div style={{ flex: 3, display: "flex", flexDirection: "column", gap: 12, minWidth: 0 }}>
        <Space style={{ justifyContent: "space-between" }}>
          <Typography.Title level={4} style={{ margin: 0 }}>
            Haiven Coordinator
          </Typography.Title>
          <Button onClick={handleNewChat}>New chat</Button>
        </Space>
        <div style={{ flex: 1, overflowY: "auto" }} data-testid="haiven-messages">
          {chat.messages.length === 0 && (
            <Typography.Paragraph type="secondary">
              Describe a goal, for example: research an idea, define a project for it, then build its tasks.
            </Typography.Paragraph>
          )}
          {chat.messages.map((message, index) => (
            <Card
              key={index}
              size="small"
              style={{ marginBottom: 8, background: message.role === "user" ? "#f5f5f5" : undefined }}
            >
              <MarkdownRenderer content={message.content} />
            </Card>
          ))}
          {chat.approval && (
            <ApprovalCard
              key={JSON.stringify(chat.approval)}
              approval={chat.approval}
              onDecide={chat.decide}
              disabled={chat.answering}
            />
          )}
        </div>
        <Space.Compact style={{ width: "100%" }}>
          <Input.TextArea
            aria-label="Message"
            value={input}
            disabled={Boolean(chat.approval)}
            placeholder={chat.approval ? "Answer the approval first" : "What do you want to do?"}
            onChange={(event) => setInput(event.target.value)}
            onPressEnter={(event) => {
              if (!event.shiftKey) {
                event.preventDefault();
                handleSend();
              }
            }}
            autoSize={{ minRows: 2, maxRows: 6 }}
          />
          <Button type="primary" onClick={handleSend} loading={chat.answering} disabled={Boolean(chat.approval)}>
            Send
          </Button>
        </Space.Compact>
      </div>
      <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: 12, minWidth: 240 }}>
        <Card size="small" title="Plan">
          {chat.todos.length === 0 ? (
            <Typography.Text type="secondary">No plan yet</Typography.Text>
          ) : (
            chat.todos.map((todo, index) => (
              <div key={index}>
                <Tag color={TODO_COLORS[todo.status] || "default"}>{todo.status}</Tag> {todo.content}
              </div>
            ))
          )}
        </Card>
        <Card size="small" title="Runs">
          {chat.runs.length === 0 ? (
            <Typography.Text type="secondary">No runs started</Typography.Text>
          ) : (
            <Space direction="vertical" style={{ width: "100%" }}>
              {chat.runs.map((run) => (
                <RunCard key={run.runId} run={run} />
              ))}
            </Space>
          )}
        </Card>
        {toolSteps.length > 0 && (
          <Card size="small" title="Steps">
            {toolSteps.map((step, index) => (
              <div key={index}>
                <Tag>{step.subagent ? `research: ${step.tool}` : step.tool}</Tag>
              </div>
            ))}
          </Card>
        )}
      </div>
    </div>
  );
};

export default HaivenPage;
