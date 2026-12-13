// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import React from "react";
import { Alert, Button } from "antd";

/*
 A server run that stopped without finishing: interrupted (a restart cut it
 off mid-step) or errored (a step raised). Recover continues it from where it
 stopped; steps that had finished are not run again.

 stopped: the run hook's `stopped` ({interrupted, errored, error}) or null
 running: whether the run is being advanced (the alert hides meanwhile)
 onRecover(): continue the run
*/
const RunRecoveryAlert = ({ stopped, running, onRecover, what = "run" }) => {
  if (!stopped || running) return null;
  const message = stopped.errored
    ? `The ${what} stopped on an error`
    : `The ${what} was interrupted by a server restart`;
  return (
    <Alert
      type={stopped.errored ? "error" : "warning"}
      showIcon
      style={{ marginBottom: 12 }}
      data-testid="run-recovery-alert"
      message={message}
      description={
        <div>
          {stopped.errored && stopped.error && <div style={{ marginBottom: 8 }}>{stopped.error}</div>}
          <div style={{ marginBottom: 8 }}>
            Recover continues it from where it stopped; finished steps are not run again.
          </div>
          <Button type="primary" size="small" onClick={onRecover}>
            Recover
          </Button>
        </div>
      }
    />
  );
};

export default RunRecoveryAlert;
