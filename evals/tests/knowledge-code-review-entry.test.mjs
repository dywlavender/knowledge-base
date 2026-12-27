import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const entryUrl = new URL(
  "../../.agents/skills/knowledge-code-review/SKILL.md",
  import.meta.url,
);
const entry = await readFile(entryUrl, "utf8");

test("the review entry uses at most one third of the prior prompt budget", () => {
  const priorEntryBytes = 6560;
  const budget = Math.floor(priorEntryBytes / 3);
  const entryBytes = Buffer.byteLength(entry, "utf8");

  assert.ok(entryBytes <= budget, `Entry uses ${entryBytes} of ${budget} bytes`);
});

test("the review entry links to nonempty on-demand references", async () => {
  const links = entry.matchAll(/\[[^\]\n]+\]\((references\/[^)\s]+)\)/g);
  const references = new Set(Array.from(links, ([, ref]) => ref));

  assert.ok(references.size > 0);
  for (const ref of references) {
    const content = await readFile(new URL(ref, entryUrl), "utf8");
    assert.ok(content.trim().length > 0, `Empty review reference: ${ref}`);
  }
});

test("the review entry carries the evidence fields in its own prompt", () => {
  const fields = [
    "findings",
    "open_questions",
    "location",
    "question",
    "trigger",
    "mechanism",
    "impact",
    "suggestion",
    "evidence_needed",
    "check",
  ];

  for (const field of fields) {
    assert.ok(entry.includes(`\`${field}\``), `Missing prompt field: ${field}`);
  }
});

test("core methodology skill entries stay compact and link to nonempty references", async () => {
  const skills = [
    ["knowledge-build", 2800],
    ["knowledge-requirement-review", 2800],
    ["knowledge-test-design", 2800],
    ["knowledge-code-development", 2800],
  ];
  for (const [name, maxBytes] of skills) {
    const url = new URL(`../../.agents/skills/${name}/SKILL.md`, import.meta.url);
    const content = await readFile(url, "utf8");
    const bytes = Buffer.byteLength(content, "utf8");
    assert.ok(bytes <= maxBytes, `${name}/SKILL.md uses ${bytes} > ${maxBytes} bytes`);
    const refs = new Set(
      Array.from(content.matchAll(/\[[^\]\n]+\]\((references\/[^)#\s]+)\)/g), ([, ref]) => ref),
    );
    assert.ok(refs.size > 0, `${name}/SKILL.md should link to on-demand references`);
    for (const ref of refs) {
      const refBody = await readFile(new URL(ref, url), "utf8");
      assert.ok(refBody.trim().length > 0, `Empty reference ${name}/${ref}`);
    }
  }
});
