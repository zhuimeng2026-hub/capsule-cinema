#!/usr/bin/env node
// Cross-platform test runner.
//
// Replaces the POSIX-only `${PYTHON_BIN:-python3.12}` shell expansion that the
// npm "test" script used. npm runs scripts through cmd.exe on Windows, where
// that expansion is a syntax error, so the suite could not start there.
//
// It also picks a working interpreter: a bare `python` on PATH may be the
// Microsoft Store alias stub, which exits with code 49 and prints nothing.

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));

function isPathLike(candidate) {
  return candidate.includes("/") || candidate.includes("\\");
}

function findPython() {
  const candidates = [];
  if (process.env.PYTHON_BIN) candidates.push(process.env.PYTHON_BIN);
  candidates.push(
    join(ROOT, ".venv", "Scripts", "python.exe"),
    join(ROOT, ".venv", "bin", "python"),
    "python3.12",
    "python3",
    "python",
  );
  for (const candidate of candidates) {
    if (isPathLike(candidate)) {
      if (existsSync(candidate)) return candidate;
      continue;
    }
    const probe = spawnSync(candidate, ["--version"], { encoding: "utf8" });
    if (!probe.error && probe.status === 0) return candidate;
  }
  return null;
}

function run(python, args, label) {
  const result = spawnSync(python, args, { cwd: ROOT, stdio: "inherit" });
  if (result.error) {
    console.error(`[FAIL] ${label}: ${result.error.message}`);
    return 1;
  }
  if (result.status !== 0) {
    console.error(`[FAIL] ${label} (exit ${result.status})`);
    return 1;
  }
  console.log(`[PASS] ${label}`);
  return 0;
}

const python = findPython();
if (!python) {
  console.error(
    "[FAIL] no usable Python found. Set PYTHON_BIN, or create .venv with `python -m venv .venv`."
  );
  process.exit(1);
}
console.log(`Python: ${python}`);

// Compile every module under scripts/ and lib/. A walk beats an explicit file
// list here: the list cannot grow without someone remembering to edit it, and
// passing ~60 paths on one command line overflows the Windows command limit.
const COMPILE_ALL = [
  "import compileall, sys",
  "ok = all(",
  "    compileall.compile_dir(target, quiet=1, force=True)",
  "    for target in ('scripts', 'lib')",
  ")",
  "sys.exit(0 if ok else 1)",
].join("\n");

let failures = 0;
failures += run(python, ["-c", COMPILE_ALL], "compile all modules");
failures += run(
  python,
  [join("scripts", "validate_skill_distribution.py")],
  "validate skill distribution"
);
failures += run(
  python,
  [join("scripts", "mcp_server.py"), "--check"],
  "mcp server startup"
);
// The MCP suite drives the real protocol over stdio. It is skipped, not
// failed, when the MCP SDK is absent so a slim install still passes.
failures += run(
  python,
  [join("scripts", "test_mcp_server.py")],
  "mcp server protocol"
);

failures += run(python, ["-m", "unittest", "discover", "-s", "tests"], "Python unit tests");

if (failures) {
  console.error(`${failures} check(s) failed.`);
  process.exit(1);
}
console.log("All checks passed.");
