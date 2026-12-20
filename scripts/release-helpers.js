#!/usr/bin/env node
"use strict";

const fs = require("node:fs");

function fail(message, code = 1) {
  console.error(message);
  process.exit(code);
}

function findMatchingBrace(source, openIndex) {
  if (source[openIndex] !== "{") fail("Expected a JSON object start.");
  let depth = 0;
  let inString = false;
  let escaped = false;

  for (let i = openIndex; i < source.length; i += 1) {
    const character = source[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (character === "\\") escaped = true;
      else if (character === '"') inString = false;
      continue;
    }
    if (character === '"') inString = true;
    else if (character === "{") depth += 1;
    else if (character === "}" && --depth === 0) return i;
  }

  fail("Could not find the end of a JSON object.");
}

function readWorkspace(source, workspaceKey, expectedName) {
  let lock;
  try {
    lock = JSON.parse(source);
  } catch (error) {
    fail(`Could not parse package lock JSON: ${error.message}`);
  }

  const workspace = lock.packages && lock.packages[workspaceKey];
  if (!workspace || workspace.name !== expectedName || typeof workspace.version !== "string") {
    fail(`Workspace '${workspaceKey}' with package name '${expectedName}' was not found in the package lock.`);
  }
  return workspace;
}

function findWorkspaceBlock(source, workspaceKey, expectedName) {
  const packagesMatch = /"packages"\s*:\s*\{/.exec(source);
  if (!packagesMatch) fail("The package lock has no packages object.");

  const packagesOpen = source.indexOf("{", packagesMatch.index);
  const packagesClose = findMatchingBrace(source, packagesOpen);
  const keyToken = JSON.stringify(workspaceKey);
  let searchFrom = packagesOpen + 1;

  while (searchFrom < packagesClose) {
    const keyIndex = source.indexOf(keyToken, searchFrom);
    if (keyIndex < 0 || keyIndex >= packagesClose) break;

    let cursor = keyIndex + keyToken.length;
    while (/\s/.test(source[cursor] || "")) cursor += 1;
    if (source[cursor] !== ":") {
      searchFrom = keyIndex + keyToken.length;
      continue;
    }
    cursor += 1;
    while (/\s/.test(source[cursor] || "")) cursor += 1;
    if (source[cursor] !== "{") {
      searchFrom = keyIndex + keyToken.length;
      continue;
    }

    const blockEnd = findMatchingBrace(source, cursor);
    const blockText = source.slice(cursor, blockEnd + 1);
    let block;
    try {
      block = JSON.parse(blockText);
    } catch (error) {
      fail(`Could not parse workspace '${workspaceKey}': ${error.message}`);
    }
    if (block.name === expectedName) {
      return { start: cursor, end: blockEnd, text: blockText };
    }
    searchFrom = blockEnd + 1;
  }

  fail(`Workspace '${workspaceKey}' with package name '${expectedName}' was not found in package-lock.json.`);
}

function readVersion(filePath, workspaceKey, expectedName) {
  const source = fs.readFileSync(filePath, "utf8");
  const workspace = readWorkspace(source, workspaceKey, expectedName);
  process.stdout.write(workspace.version);
}

function setVersion(filePath, workspaceKey, expectedName, version) {
  if (!/^\d+\.\d+\.\d+$/.test(version)) fail(`Invalid version '${version}'.`);
  const source = fs.readFileSync(filePath, "utf8");
  readWorkspace(source, workspaceKey, expectedName);
  const block = findWorkspaceBlock(source, workspaceKey, expectedName);
  const escapedName = JSON.stringify(expectedName).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const versionPattern = new RegExp(
    '("name"\\s*:\\s*' + escapedName + '\\s*,\\s*"version"\\s*:\\s*")([^"\\r\\n]+)(")'
  );
  const match = versionPattern.exec(block.text);
  if (!match) fail(`Could not find the version field for workspace '${workspaceKey}'.`);

  const updatedBlock = block.text.replace(versionPattern, `$1${version}$3`);
  const updated = source.slice(0, block.start) + updatedBlock + source.slice(block.end + 1);
  fs.writeFileSync(filePath, updated, "utf8");
}

const [, , command, filePath, workspaceKey, expectedName, version] = process.argv;
if (command === "read-workspace-version" && filePath && workspaceKey && expectedName) {
  readVersion(filePath, workspaceKey, expectedName);
} else if (command === "set-workspace-version" && filePath && workspaceKey && expectedName && version) {
  setVersion(filePath, workspaceKey, expectedName, version);
} else {
  fail("Usage: release-helpers.js <read-workspace-version|set-workspace-version> <lockfile> <workspace> <package-name> [version].");
}
