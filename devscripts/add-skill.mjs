#!/usr/bin/env node
// © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
//
// Add a skill to a Haiven knowledge pack with `npx skills`, after you approve it.
//
//   node devscripts/add-skill.mjs <package> --skill <name> --category <category> [--pack <path>]
//
// Run it in a container with the pack mounted, for example:
//
//   docker run --rm -it -v /path/to/knowledge-pack:/pack -v $PWD/devscripts:/devscripts \
//     node:22.18.0-alpine node /devscripts/add-skill.mjs vercel-labs/agent-skills \
//     --skill <name> --category stack --pack /pack
//
// 1. `npx skills add` fetches the skill into a throwaway folder (never into the pack).
// 2. You review it: source, hash, every file (scripts flagged) and the full SKILL.md.
// 3. Only on "yes" is it copied to <pack>/skills/<category>/<name>, and its
//    provenance recorded in <pack>/skills/skills-lock.json.
// Installing does not activate it: a prompt (frontmatter `skills:`) or a
// project (its pinned `skills`) has to name it.
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline/promises";

const SKILLS_CLI = "skills@1.8.1"; // pinned: a new CLI version is a reviewed change
const NAME = /^[a-z0-9][a-z0-9-]{0,63}$/;
const SCRIPT_EXTENSIONS = [".sh", ".bash", ".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".ps1", ".bat", ".exe"];

function parseArgs(argv) {
  const args = { pack: process.cwd() };
  const positional = [];
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    if (["--skill", "--category", "--pack"].includes(flag)) args[flag.slice(2)] = argv[++i];
    else if (flag === "--help" || flag === "-h") args.help = true;
    else positional.push(flag);
  }
  args.package = positional[0];
  return args;
}

function fail(message) {
  console.error(`\n✗ ${message}`);
  process.exit(1);
}

function filesIn(folder) {
  return fs.readdirSync(folder, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => path.join(entry.parentPath ?? entry.path, entry.name))
    .sort();
}

function isScript(file) {
  const executable = (fs.statSync(file).mode & 0o111) !== 0;
  return executable || SCRIPT_EXTENSIONS.includes(path.extname(file).toLowerCase());
}

function fetchSkill(pkg, skill) {
  const workdir = fs.mkdtempSync(path.join(os.tmpdir(), "haiven-skill-"));
  const result = spawnSync(
    "npx",
    ["-y", SKILLS_CLI, "add", pkg, "--skill", skill, "--agent", "claude-code", "--copy", "--yes"],
    {
      cwd: workdir,
      stdio: ["ignore", "inherit", "inherit"],
      env: { ...process.env, DISABLE_TELEMETRY: "1", DO_NOT_TRACK: "1" },
    },
  );
  if (result.status !== 0) fail(`npx ${SKILLS_CLI} add failed (exit ${result.status}).`);
  const folder = path.join(workdir, ".claude", "skills", skill);
  if (!fs.existsSync(path.join(folder, "SKILL.md"))) {
    fail(`${pkg} has no skill called "${skill}". List them with: npx ${SKILLS_CLI} add ${pkg} --list`);
  }
  let lock = {};
  try {
    lock = JSON.parse(fs.readFileSync(path.join(workdir, "skills-lock.json"), "utf8")).skills?.[skill] ?? {};
  } catch {
    // no lock entry: the review shows the source as given
  }
  return { workdir, folder, lock };
}

function review({ folder, lock }, pkg, target) {
  const files = filesIn(folder);
  const scripts = files.filter(isScript);
  console.log("\n================ Review before installing ================");
  console.log(`Source:   ${lock.source ?? pkg}${lock.skillPath ? ` (${lock.skillPath})` : ""}`);
  if (lock.computedHash) console.log(`Hash:     ${lock.computedHash}`);
  console.log(`Install:  ${target}${fs.existsSync(target) ? "   ⚠ replaces the installed version" : ""}`);
  console.log("Files:");
  for (const file of files) {
    const flag = scripts.includes(file) ? "   ⚠ script" : "";
    console.log(`  ${path.relative(folder, file)} (${fs.statSync(file).size} bytes)${flag}`);
  }
  if (scripts.length) {
    console.log("\n⚠ This skill contains scripts. Haiven agents can read them but have no tool to run them;");
    console.log("  still, a skill's text steers the agent, so read it as you would code.");
  }
  console.log("\n---------------------------- SKILL.md ----------------------------");
  console.log(fs.readFileSync(path.join(folder, "SKILL.md"), "utf8"));
  console.log("------------------------------------------------------------------");
}

async function approved(question) {
  if (!process.stdin.isTTY) {
    console.log(`${question} (no terminal to answer: run with docker -it)`);
    return false;
  }
  const prompt = readline.createInterface({ input: process.stdin, output: process.stdout });
  const answer = await prompt.question(`${question} Type "yes" to install: `);
  prompt.close();
  return answer.trim().toLowerCase() === "yes";
}

function install({ folder, lock }, pkg, skillsDir, name, target) {
  fs.rmSync(target, { recursive: true, force: true });
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.cpSync(folder, target, { recursive: true });

  const lockFile = path.join(skillsDir, "skills-lock.json");
  let installed = { version: 1, skills: {} };
  if (fs.existsSync(lockFile)) installed = JSON.parse(fs.readFileSync(lockFile, "utf8"));
  installed.skills[name] = {
    source: lock.source ?? pkg,
    sourceType: lock.sourceType,
    skillPath: lock.skillPath,
    computedHash: lock.computedHash,
    installedAt: new Date().toISOString(),
  };
  fs.writeFileSync(lockFile, JSON.stringify(installed, null, 2) + "\n");
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help || !args.package || !args.skill || !args.category) {
    console.log("Usage: node devscripts/add-skill.mjs <package> --skill <name> --category <category> [--pack <path>]");
    process.exit(args.help ? 0 : 1);
  }
  if (!NAME.test(args.skill)) fail(`Skill name "${args.skill}" must be lowercase letters, digits and dashes.`);
  if (!NAME.test(args.category)) fail(`Category "${args.category}" must be lowercase letters, digits and dashes.`);
  const skillsDir = path.join(path.resolve(args.pack), "skills");
  if (!fs.existsSync(path.join(path.resolve(args.pack), "prompts"))) {
    fail(`${args.pack} does not look like a knowledge pack (no prompts/ folder). Pass --pack.`);
  }

  const name = `${args.category}/${args.skill}`;
  const target = path.join(skillsDir, args.category, args.skill);
  const fetched = fetchSkill(args.package, args.skill);
  try {
    review(fetched, args.package, target);
    if (!(await approved(`Install ${name} into the knowledge pack?`))) {
      console.log("\nNot installed.");
      return;
    }
    install(fetched, args.package, skillsDir, name, target);
    console.log(`\n✓ Installed ${name}. It is not active yet: name it in a prompt's frontmatter`);
    console.log(`  (skills: ["${name}"]) or pin it on a project:`);
    console.log(`  PUT /api/projects/<project id>  {"skills": ["${name}"]}`);
  } finally {
    fs.rmSync(fetched.workdir, { recursive: true, force: true });
  }
}

main();
