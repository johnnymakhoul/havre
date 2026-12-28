// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import React, { useCallback, useEffect, useState } from "react";
import { Alert, Button, Empty, Space, Tag, Typography } from "antd";
import { RiRefreshLine } from "react-icons/ri";
import { getFactory } from "../app/_boba_api";
import FactoryRequests from "../app/_factory_requests";

const REFRESH_MS = 15000;

/*
 The Discord factory (AGENTS_FACTORY): the requests it found in the channel and
 what became of them. Read-only, because builds are approved in Discord.
*/
const FactoryPage = ({ featureToggleConfig = {} }) => {
  const enabled = featureToggleConfig.AGENTS_FACTORY === true;
  const [factory, setFactory] = useState(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(
    () =>
      getFactory(
        (data) => {
          setFactory(data);
          setFailed(false);
        },
        () => setFailed(true),
      ),
    [],
  );

  useEffect(() => {
    if (!enabled) return;
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => clearInterval(timer);
  }, [enabled, load]);

  if (!enabled) {
    return <Empty description="The factory is not enabled." />;
  }

  const watching = factory?.mode === "watch";
  return (
    <div style={{ padding: 24, maxWidth: 1200, margin: "0 auto" }}>
      <Space style={{ width: "100%", justifyContent: "space-between" }}>
        <Typography.Title level={3} style={{ margin: 0 }}>
          Factory
        </Typography.Title>
        <Button icon={<RiRefreshLine />} onClick={load}>
          Refresh
        </Button>
      </Space>
      {failed && (
        <Alert
          type="error"
          showIcon
          style={{ marginTop: 16 }}
          message="The factory's status could not be loaded."
        />
      )}
      {factory && (
        <>
          <Space wrap size="middle" style={{ margin: "12px 0 16px" }}>
            <Tag color={watching ? "default" : "green"}>
              {watching ? "Watch mode" : "Live"}
            </Tag>
            <Tag color={factory.discordConnected ? "green" : "red"}>
              {factory.discordConnected
                ? "Discord connected"
                : "Discord not connected"}
            </Tag>
            {factory.repo && <Typography.Text>{factory.repo}</Typography.Text>}
            <Typography.Text type="secondary">
              Last 24 hours: {factory.limits.issues.used} of{" "}
              {factory.limits.issues.max} issues, {factory.limits.builds.used}{" "}
              of {factory.limits.builds.max} builds
            </Typography.Text>
          </Space>
          {factory.problems.map((problem) => (
            <Alert
              key={problem}
              type="error"
              showIcon
              style={{ marginBottom: 12 }}
              message={problem}
            />
          ))}
          {watching && (
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 12 }}
              message="In watch mode, Havre lists what it would do and writes nothing to Discord or GitHub."
            />
          )}
          {factory.failedEvaluations.length > 0 && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 12 }}
              message="Some conversations could not be evaluated and were skipped"
              description={factory.failedEvaluations.map(({ error, at }) => (
                <div key={at}>
                  {new Date(at * 1000).toLocaleString()}: {error}
                </div>
              ))}
            />
          )}
          <FactoryRequests requests={factory.requests} />
        </>
      )}
    </div>
  );
};

export default FactoryPage;
