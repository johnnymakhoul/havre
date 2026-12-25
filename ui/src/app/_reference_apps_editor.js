// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import React from "react";
import { Button, Input, Select } from "antd";
import { RiAddLine, RiCompass3Line, RiDeleteBinLine } from "react-icons/ri";

const RUNTIME_OPTIONS = [
  { value: "node", label: "Node.js / TypeScript" },
  { value: "python", label: "Python" },
];

const EMPTY_REFERENCE_APP = {
  name: "",
  repoUrl: "",
  ref: "",
  runtime: "node",
  tags: [],
  conventionsPath: "",
  token: "",
};

export const cleanReferenceApps = (apps) =>
  (apps || [])
    .map((app) => {
      const cleaned = {
        name: (app.name || "").trim(),
        repoUrl: (app.repoUrl || "").trim(),
        runtime: (app.runtime || "").trim(),
      };
      const ref = (app.ref || "").trim();
      const conventionsPath = (app.conventionsPath || "").trim();
      const token = (app.token || "").trim();
      const tags = (app.tags || []).map((t) => t.trim()).filter(Boolean);
      if (ref) cleaned.ref = ref;
      if (conventionsPath) cleaned.conventionsPath = conventionsPath;
      if (token) cleaned.token = token;
      if (tags.length > 0) cleaned.tags = tags;
      return cleaned;
    })
    .filter((app) => app.name || app.repoUrl);

export const referenceAppsError = (apps) => {
  const names = new Set();
  for (const app of apps) {
    if (!app.name || !app.repoUrl || !app.runtime) {
      return "Each reference app needs a name, a repository URL and a runtime";
    }
    if (names.has(app.name)) {
      return `Reference app name "${app.name}" is used twice`;
    }
    names.add(app.name);
  }
  return null;
};

const ReferenceAppsEditor = ({ value, onChange }) => {
  const apps = value || [];

  const update = (index, field, fieldValue) => {
    onChange(
      apps.map((app, i) =>
        i === index ? { ...app, [field]: fieldValue } : app,
      ),
    );
  };

  const remove = (index) => onChange(apps.filter((_, i) => i !== index));

  const add = () => onChange([...apps, { ...EMPTY_REFERENCE_APP }]);

  return (
    <div
      data-testid="reference-apps-section"
      style={{
        marginTop: "16px",
        padding: "12px",
        background: "#f9fafb",
        borderRadius: "6px",
        border: "1px solid #e5e7eb",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "6px",
          fontWeight: 600,
        }}
      >
        <RiCompass3Line /> Reference apps
      </div>
      <p style={{ fontSize: "12px", color: "#6b7280", margin: "4px 0 8px" }}>
        Codebases the coding agent follows. New spikes start from a matching
        one; tasks on your repository get it read-only next to the code.
      </p>

      {apps.map((app, index) => (
        <div
          key={index}
          data-testid={`reference-app-${index}`}
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: "6px",
            padding: "8px 0",
            borderTop: index > 0 ? "1px solid #e5e7eb" : "none",
          }}
        >
          <Input
            size="small"
            placeholder="Name, e.g. api-ref"
            value={app.name}
            onChange={(e) => update(index, "name", e.target.value)}
            data-testid={`reference-app-name-${index}`}
          />
          <Select
            size="small"
            options={RUNTIME_OPTIONS}
            value={app.runtime}
            onChange={(runtime) => update(index, "runtime", runtime)}
            data-testid={`reference-app-runtime-${index}`}
          />
          <Input
            size="small"
            style={{ gridColumn: "1 / span 2" }}
            placeholder="https://github.com/org/reference-app"
            value={app.repoUrl}
            onChange={(e) => update(index, "repoUrl", e.target.value)}
            data-testid={`reference-app-repo-url-${index}`}
          />
          <Input
            size="small"
            placeholder="Branch, tag or commit SHA (optional)"
            value={app.ref || ""}
            onChange={(e) => update(index, "ref", e.target.value)}
            data-testid={`reference-app-ref-${index}`}
          />
          <Input
            size="small"
            placeholder="Conventions file, e.g. CONVENTIONS.md"
            value={app.conventionsPath || ""}
            onChange={(e) => update(index, "conventionsPath", e.target.value)}
            data-testid={`reference-app-conventions-${index}`}
          />
          <Input
            size="small"
            placeholder="Tags, comma separated (optional)"
            value={(app.tags || []).join(",")}
            onChange={(e) => update(index, "tags", e.target.value.split(","))}
            data-testid={`reference-app-tags-${index}`}
          />
          <Input.Password
            size="small"
            placeholder="Token (optional; project token if empty)"
            value={app.token || ""}
            onChange={(e) => update(index, "token", e.target.value)}
            data-testid={`reference-app-token-${index}`}
          />
          <Button
            size="small"
            type="link"
            danger
            onClick={() => remove(index)}
            data-testid={`reference-app-remove-${index}`}
            aria-label="Remove reference app"
            style={{ justifySelf: "start", padding: 0 }}
          >
            <RiDeleteBinLine /> Remove
          </Button>
        </div>
      ))}

      <Button
        size="small"
        onClick={add}
        data-testid="add-reference-app-button"
        style={{ marginTop: "6px" }}
      >
        <RiAddLine /> Add reference app
      </Button>
    </div>
  );
};

export default ReferenceAppsEditor;
