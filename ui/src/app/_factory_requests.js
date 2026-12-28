// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import React from "react";
import { Table, Tag, Tooltip, Typography } from "antd";
import MarkdownRenderer from "./_markdown_renderer";

const STATES = {
  watched: { label: "Would create", color: "default" },
  asking: { label: "Asked a question", color: "gold" },
  waiting: { label: "Waiting for its issue", color: "gold" },
  creating: { label: "Creating the issue", color: "blue" },
  open: { label: "Awaiting approval", color: "gold" },
  queued: { label: "Build queued", color: "blue" },
  building: { label: "Building", color: "blue" },
  done: { label: "Pull request opened", color: "green" },
  failed: { label: "Build failed", color: "red" },
  duplicate: { label: "Already known", color: "default" },
  rejected: { label: "Rejected", color: "default" },
  expired: { label: "No answer", color: "default" },
};

// In watch mode nothing happens, so say what would have happened.
const stateOf = (request) => {
  if (request.state === "watched" && request.issueUrl) {
    return { label: "Would link a known request", color: "default" };
  }
  if (request.state === "watched" && request.question) {
    return { label: "Would ask a question", color: "default" };
  }
  return STATES[request.state] || { label: request.state, color: "default" };
};

const ExternalLink = ({ href, children }) =>
  href?.startsWith("https://") ? (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ) : null;

const shortTime = (seconds) =>
  new Date(seconds * 1000).toLocaleString([], {
    dateStyle: "short",
    timeStyle: "short",
  });

const columns = [
  {
    title: "Request",
    key: "title",
    render: (_, request) => (
      <>
        <Tag>{request.kind === "bug" ? "Bug" : "Feature"}</Tag>
        <Typography.Text strong>{request.title}</Typography.Text>
        {request.error && (
          <div>
            <Typography.Text type="danger">{request.error}</Typography.Text>
          </div>
        )}
      </>
    ),
  },
  {
    title: "Status",
    key: "state",
    width: 175,
    render: (_, request) => {
      const { label, color } = stateOf(request);
      return <Tag color={color}>{label}</Tag>;
    },
  },
  {
    title: "Links",
    key: "links",
    width: 125,
    render: (_, request) => (
      <div style={{ display: "flex", flexDirection: "column" }}>
        <ExternalLink href={request.conversationUrl}>Conversation</ExternalLink>
        <ExternalLink href={request.issueUrl}>
          {request.issueNumber
            ? `Issue #${request.issueNumber}`
            : "Known request"}
        </ExternalLink>
        <ExternalLink href={request.prUrl}>Pull request</ExternalLink>
      </div>
    ),
  },
  {
    title: "Found",
    key: "createdAt",
    width: 160,
    render: (_, request) => (
      <Tooltip title={`Last change: ${shortTime(request.changedAt)}`}>
        <span>{shortTime(request.createdAt)}</span>
      </Tooltip>
    ),
  },
];

const FactoryRequests = ({ requests }) => (
  <Table
    rowKey="id"
    size="middle"
    columns={columns}
    dataSource={requests}
    scroll={{ x: 640 }}
    pagination={{
      pageSize: 25,
      hideOnSinglePage: true,
      showSizeChanger: false,
    }}
    locale={{ emptyText: "No requests found yet" }}
    expandable={{
      expandedRowRender: (request) => (
        <div style={{ maxWidth: 760 }}>
          <MarkdownRenderer content={request.summary} />
          {request.question && (
            <Typography.Paragraph>
              <strong>Question:</strong> {request.question}
            </Typography.Paragraph>
          )}
        </div>
      ),
    }}
  />
);

export default FactoryRequests;
