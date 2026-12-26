const test = require("node:test");
const assert = require("node:assert/strict");
const { dependabotDisposition, isDependencyOnlyUpdate } = require("./dependabot_product_updates.cjs");

const repository = { owner: "gobifrost", repo: "bifrost" };
const path = "product-updates/dispositions/pr-920.json";

function fixture() {
  const pr = {
    number: 920, html_url: "https://github.com/gobifrost/bifrost/pull/920",
    base: { sha: "a".repeat(40) }, head: { sha: "b".repeat(40) },
  };
  const files = { "product-updates/dispositions.json": { schema_version: 1, inventory: {} } };
  const github = { rest: { repos: { async getContent(args) {
    assert.equal(args.ref, pr.head.sha);
    if (!Object.hasOwn(files, args.path)) throw Object.assign(new Error("Not Found"), { status: 404 });
    return { data: { type: "file", encoding: "base64", content: Buffer.from(JSON.stringify(files[args.path])).toString("base64") } };
  } } } };
  return { files, run: alertState => dependabotDisposition({ github, repository, pr, alertState }) };
}

test("prepares an omission file and preserves the advisory review evidence", async () => {
  for (const state of ["", "OPEN", "FIXED", "DISMISSED"]) {
    const { approved, addition } = await fixture().run(state);
    assert.equal(approved, false);
    assert.equal(addition.path, path);
    const item = JSON.parse(Buffer.from(addition.contents, "base64").toString("utf8"));
    assert.equal(item.key, "pr:920");
    assert.equal(item.classification, "omit");
    assert.equal(item.review.status, "approved");
    assert.equal(item.security_review?.status, state === "OPEN" ? "required" : undefined);
  }
});

test("leaves existing dispositions untouched and exposes approval state", async () => {
  const f = fixture();
  for (const status of ["draft", "approved"]) {
    f.files[path] = { key: "pr:920", classification: "highlight", review: { status } };
    assert.deepEqual(await f.run("OPEN"), { approved: status === "approved" });
  }
});

test("rejects mismatched files, legacy ledgers, and unknown advisory state", async () => {
  const f = fixture();
  f.files[path] = { key: "pr:921" };
  await assert.rejects(f.run(""), /does not hold pr:920/);
  f.files["product-updates/dispositions.json"].items = {};
  await assert.rejects(f.run(""), /Invalid canonical disposition ledger/);
  await assert.rejects(f.run("unknown"), /Unknown/);
});

test("accepts dependency files and the PR's own disposition only", () => {
  const dependency = { filename: "client/package-lock.json", status: "modified" };
  assert.ok(isDependencyOnlyUpdate([dependency, { filename: path, status: "added" }], 920));
  assert.equal(isDependencyOnlyUpdate([], 920), false);
  for (const file of [
    { filename: "api/src/main.py", status: "modified" },
    { filename: "client/package-lock.json", status: "renamed" },
    { filename: "product-updates/dispositions/pr-921.json", status: "added" },
  ]) assert.equal(isDependencyOnlyUpdate([dependency, file], 920), false);
});

test("workflow edits must update the same fully pinned action", () => {
  const old = `actions/checkout@${"a".repeat(40)}`;
  const next = `actions/checkout@${"b".repeat(40)}`;
  const patch = `@@ -1 +1 @@\n-        uses: ${old} # v1\n+        uses: ${next} # v2`;
  const file = { filename: ".github/workflows/ci.yml", status: "modified" };
  assert.ok(isDependencyOnlyUpdate([{ ...file, patch }], 920));
  for (const bad of [undefined, "+        run: echo unsafe", patch.replace(next, `other/action@${"b".repeat(40)}`), patch.replace(next, "actions/checkout@main")]) {
    assert.equal(isDependencyOnlyUpdate([{ ...file, patch: bad }], 920), false);
  }
});

test("accepts only a one-line pinned Playwright image update in the runner Dockerfile", () => {
  const oldPin = `FROM mcr.microsoft.com/playwright:v1.2.0-jammy@sha256:${"a".repeat(64)}`;
  const newPin = `FROM mcr.microsoft.com/playwright:v1.2.1-jammy@sha256:${"b".repeat(64)}`;
  const file = {
    filename: "client/Dockerfile.playwright", status: "modified", additions: 1, deletions: 1,
    patch: `@@ -11 +11 @@\n-${oldPin}\n+${newPin}`,
  };
  assert.ok(isDependencyOnlyUpdate([file], 920));
  for (const change of [
    { patch: undefined },
    { status: "added" },
    { additions: 2, patch: `${file.patch}\n+RUN npm install` },
    { patch: file.patch.replace(newPin, "FROM mcr.microsoft.com/playwright:v1.2.1-jammy") },
    { patch: file.patch.replace(newPin, newPin.replace("mcr.microsoft.com", "example.com")) },
  ]) assert.equal(isDependencyOnlyUpdate([{ ...file, ...change }], 920), false);
});
