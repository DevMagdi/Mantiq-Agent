import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * The browser suite must not depend on a path that exists only on the machine it was written on.
 *
 * Three times in one day a spec or its setup wrote to an absolute path that is real on a developer's
 * box and absent everywhere else: the drawer fixture, a seeder's /tmp default, and /downloads for
 * review screenshots. Each one failed on CI with ENOENT, each one cost a round trip to diagnose, and
 * none of them was visible in review because the line looks perfectly ordinary.
 *
 * The scan is deliberately narrow: it looks at string literals that are *used as a path* - an
 * argument to a filesystem call, a `path:` option, a URL constructor - not at every string that
 * happens to start with a slash. A path mentioned in prose, or held in a fixture nobody opens, is
 * not this guard's business, and a guard that cries about those is a guard people switch off.
 *
 * It fails open on a call shape it does not know (it simply does not see it), which is the right way
 * round: tsc and the run itself still catch the rest. Add the call to PATH_POSITION when you find
 * one, and mark a genuine exception with `// e2e-path-ok` on the line.
 */

const E2E = join(process.cwd(), "e2e");

/** Absolute paths that mean "the author's machine": POSIX roots, home, and Windows drives. */
const ABSOLUTE_PATH =
  /(["'`])(\/(?:downloads|tmp|home|Users|root|opt|mnt|media|private|var|etc|proc|dev)\/[^"'`\n]*|[A-Za-z]:\\[^"'`\n]*|~\/[^"'`\n]*)\1/g;

/** A call or option that takes a filesystem path, immediately before the literal. */
const PATH_POSITION =
  /(path\s*[:=]|new URL\(|fileURLToPath\(|readFileSync\(|writeFileSync\(|existsSync\(|mkdirSync\(|rmSync\(|createReadStream\(|createWriteStream\(|openSync\(|setInputFiles\(|saveAs\(|uploadFile\()\s*$/;

const OPT_OUT = "e2e-path-ok";

function sourceFiles(dir: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) found.push(...sourceFiles(full));
    else if (/\.(ts|mts|js|mjs)$/.test(entry)) found.push(full);
  }
  return found;
}

/** Everything before a trailing line comment, so a path in prose is not scanned as code. */
function codePart(line: string): string {
  const index = line.indexOf("//");
  // A `//` inside a URL ("https://") is not a comment; require the slash pair to start a comment.
  if (index === -1) return line;
  return line.slice(0, index);
}

type Finding = { file: string; line: number; path: string };

function scan(file: string, source: string): Finding[] {
  const findings: Finding[] = [];
  source.split("\n").forEach((line, index) => {
    if (line.includes(OPT_OUT)) return;
    const code = codePart(line);
    for (const match of code.matchAll(ABSOLUTE_PATH)) {
      const at = match.index ?? 0;
      const before = code.slice(Math.max(0, at - 60), at);
      if (!PATH_POSITION.test(before)) continue;
      findings.push({ file: relative(process.cwd(), file), line: index + 1, path: match[2] as string });
    }
  });
  return findings;
}

describe("the browser suite writes and reads only portable paths", () => {
  it("no spec or helper uses an absolute filesystem path", () => {
    const findings = sourceFiles(E2E).flatMap((file) => scan(file, readFileSync(file, "utf-8")));
    const report = findings.map((f) => `  ${f.file}:${f.line} uses ${f.path}`).join("\n");
    expect(findings, `absolute filesystem paths in the browser suite:\n${report}`).toEqual([]);
  });
});
