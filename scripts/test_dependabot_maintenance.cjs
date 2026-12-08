const test = require("node:test");
const assert = require("node:assert/strict");
const {
  listCandidates, inspectCandidate, classifyCandidate, checksAreGreen, applyCandidate,
} = require("./dependabot_maintenance.cjs");

const repository = { owner: "gobifrost", repo: "bifrost" };
const repo = { full_name: "gobifrost/bifrost" };
const bot = { login: "dependabot[bot]", type: "Bot" };
const original = "a".repeat(40);
const prepared = "b".repeat(40);
const approved = { approved: true, manualReview: false, eligible: true };

function fixture() {
  const pr = {
    number: 920, node_id: "PR_920", state: "open", user: bot,
    html_url: "https://github.com/gobifrost/bifrost/pull/920",
    base: { ref: "main", repo, sha: "c".repeat(40) },
    head: { ref: "dependabot/npm_and_yarn/client/lodash-4.0.1", sha: original, repo },
  };
  const files = [{ filename: "client/package-lock.json", status: "modified" }];
  const commits = [{
    sha: original, author: bot,
    commit: {
      verification: { verified: true },
      message: "Bump lodash\n\n---\nupdated-dependencies:\n- dependency-name: lodash\n  update-type: version-update:semver-patch\n...\n",
    },
  }];
  const checks = ["Lint & Type Check", "Unit Tests", "E2E Tests", "Product Updates"].map(name =>
    ({ name, app: { slug: "github-actions" }, conclusion: "success" }));
  const contents = {
    "product-updates/dispositions.json": { schema_version: 1 },
    "product-updates/dispositions/pr-920.json": { key: "pr:920", review: { status: "approved" } },
  };
  const alerts = [];
  const writes = [];
  const queue = { headRefOid: original, isInMergeQueue: false, mergeStateStatus: "CLEAN" };
  const github = {
    paginate: async (fn, args) => fn(args),
    rest: {
      pulls: {
        get: async () => ({ data: pr }), list: async () => [pr],
        listFiles: async () => files, listCommits: async () => commits,
      },
      checks: { listForRef: async ({ ref }) => {
        assert.equal(ref, pr.head.sha);
        return checks;
      } },
      dependabot: { listAlertsForRepo: async () => alerts },
      repos: { async getContent(args) {
        if (!Object.hasOwn(contents, args.path)) throw Object.assign(new Error("Not Found"), { status: 404 });
        return { data: { type: "file", encoding: "base64", content: Buffer.from(JSON.stringify(contents[args.path])).toString("base64") } };
      } },
      issues: { addLabels: async args => writes.push(["label", args.labels]) },
    },
    graphql: async (query, args) => {
      if (query.includes("query")) return { node: queue };
      writes.push([query.includes("createCommitOnBranch") ? "commit" : "queue", args.input]);
      return {};
    },
  };
  return {
    pr, files, commits, checks, writes, queue, github, contents, alerts,
    inspect: () => inspectCandidate({ github, repository, number: pr.number, head: pr.head.sha }),
    apply: (candidate, decision = approved, green = true, lockContents = {}) =>
      applyCandidate({ github, repository, candidate, decision, green, lockContents }),
  };
}

test("workflow-run discovery verifies the current open Dependabot head and accepts an App sender", async () => {
  const f = fixture();
  const run = {
    event: "pull_request", path: ".github/workflows/ci.yml@refs/pull/920/merge",
    head_repository: repo, head_branch: f.pr.head.ref, head_sha: original, actor: { login: "bifrost-lockfile-bot[bot]" },
  };
  const discover = workflow_run => listCandidates({
    github: f.github, repository, context: { payload: { workflow_run } },
  });
  assert.deepEqual(await discover(run), [{ number: 920, head: original }]);
  for (const change of [{ event: "push" }, { head_sha: prepared }, { path: ".github/workflows/ci-noop.yml" }, { head_repository: { full_name: "someone/fork" } }]) {
    assert.deepEqual(await discover({ ...run, ...change }), []);
  }
  f.pr.user = { login: "a-maintainer", type: "User" };
  assert.deepEqual(await discover(run), []);
});

test("a stale event cannot prepare an advanced head and unsigned commits require review", async () => {
  const f = fixture();
  assert.equal(await inspectCandidate({ github: f.github, repository, number: 920, head: prepared }), null);
  f.commits[0].commit.verification.verified = false;
  assert.equal((await f.inspect()).manualReview, true);
  assert.equal(await f.apply(await f.inspect()), "review");
  assert.deepEqual(f.writes, [["label", ["needs-review"]]]);
});

test("a verified App follow-up can be queued only after the canonical disposition and required checks pass", async () => {
  const f = fixture();
  f.pr.head.sha = prepared;
  f.queue.headRefOid = prepared;
  f.commits.push({
    sha: prepared, author: { login: "bifrost-lockfile-bot[bot]" },
    commit: { verification: { verified: true }, message: "chore(deps): record dependency update disposition" },
  });
  const candidate = await f.inspect();
  assert.equal(candidate.manualReview, false);
  assert.equal(await f.apply(candidate, approved, false), "awaiting-checks");
  assert.deepEqual(f.writes, []);
  assert.equal(await f.apply(candidate), "queued");
  assert.deepEqual(f.writes, [["queue", { pullRequestId: "PR_920", expectedHeadOid: prepared }]]);
});

test("a commit to prepare the locks and disposition cannot enqueue the old head", async () => {
  const f = fixture();
  f.pr.head.ref = "dependabot/pip/python-minor-and-patch-abcdef";
  f.files[0].filename = "pyproject.toml";
  delete f.contents["product-updates/dispositions/pr-920.json"];
  const candidate = await f.inspect();
  const decision = await classifyCandidate({ github: f.github, repository, candidate });
  assert.equal(candidate.needsLocks, true);
  const lock = Buffer.from("pip==1.2.3 --hash=sha256:abc\n");
  assert.equal(await f.apply(candidate, decision, true, {
    "requirements.lock": lock, "requirements-dev.lock": lock,
  }), "prepared");
  assert.equal(f.writes.length, 1);
  const [operation, input] = f.writes[0];
  assert.equal(operation, "commit");
  assert.equal(input.expectedHeadOid, original);
  assert.deepEqual(input.fileChanges.additions.map(item => item.path), [
    "product-updates/dispositions/pr-920.json", "requirements.lock", "requirements-dev.lock",
  ]);
});

test("minor and patch updates are eligible while a major, Docker bump, and unknown type require review", async () => {
  const f = fixture();
  const candidate = await f.inspect();
  for (const [type, ecosystem, expected] of [
    ["version-update:semver-patch", "npm_and_yarn", true],
    ["version-update:semver-minor", "pip", true],
    ["version-update:semver-major", "npm_and_yarn", false],
    ["version-update:semver-patch", "docker", false],
    ["", "npm_and_yarn", false],
  ]) {
    candidate.dependencies[0].updateType = type;
    candidate.dependencies[0].packageEcosystem = ecosystem;
    const decision = await classifyCandidate({ github: f.github, repository, candidate });
    assert.equal(decision.eligible, expected);
  }
  candidate.dependencies[0].updateType = "version-update:semver-major";
  f.alerts.push({
    state: "open",
    dependency: { manifest_path: "client/package-lock.json", package: { name: "lodash", ecosystem: "npm" } },
  });
  assert.equal((await classifyCandidate({ github: f.github, repository, candidate })).eligible, true);
});

test("a missing, pending, or foreign check cannot qualify the commit", async () => {
  const f = fixture();
  assert.equal(await checksAreGreen(f.github, repository, f.pr), true);
  f.checks[0].conclusion = null;
  assert.equal(await checksAreGreen(f.github, repository, f.pr), false);
  f.checks[0].conclusion = "success";
  f.checks[0].app.slug = "some-other-app";
  assert.equal(await checksAreGreen(f.github, repository, f.pr), false);
});

test("do not submit a second queue entry or a head that changed after checks passed", async () => {
  const f = fixture();
  const candidate = await f.inspect();
  f.queue.isInMergeQueue = true;
  assert.equal(await f.apply(candidate), "awaiting-queue");
  assert.equal(await f.apply(candidate, {
    addition: { path: "product-updates/dispositions/pr-920.json", contents: "omission" },
  }), "awaiting-queue");
  f.queue.isInMergeQueue = false;
  f.queue.headRefOid = prepared;
  assert.equal(await f.apply(candidate), "awaiting-queue");
  assert.deepEqual(f.writes, []);
});

test("honors a maintainer's existing needs-review label", async () => {
  const f = fixture();
  f.pr.labels = [{ name: "needs-review" }];
  assert.equal(await f.apply(await f.inspect()), "review");
  assert.deepEqual(f.writes, []);
});
