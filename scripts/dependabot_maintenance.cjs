const { findOpenDependabotAlert } = require("./dependabot_alert_lookup.cjs");
const {
  isDependabotPullRequest, isDependencyOnlyUpdate, dependabotDisposition,
} = require("./dependabot_product_updates.cjs");

const BOT = "dependabot[bot]";
const APP_BOT = "bifrost-lockfile-bot[bot]";
const LOCK_FILES = ["requirements.lock", "requirements-dev.lock"];
const LOCK_COMMIT = "chore(deps): regenerate requirements locks and record disposition";
const PREPARE_COMMIT = "chore(deps): record dependency update disposition";
const REQUIRED_CHECKS = ["Lint & Type Check", "Unit Tests", "E2E Tests", "Product Updates"];
const ROUTINE = new Set(["version-update:semver-patch", "version-update:semver-minor"]);
const NPM_DIRECTORIES = ["api/src/services/app_compiler", "scripts/docs", "client"];

async function listCandidates({ github, repository, context }) {
  const run = context.payload.workflow_run;
  if (run && (run.event !== "pull_request" || run.path?.split("@")[0] !== ".github/workflows/ci.yml" ||
      run.head_repository?.full_name !== `${repository.owner}/${repository.repo}` ||
      !run.head_branch.startsWith("dependabot/"))) return [];
  const options = { ...repository, state: "open", base: "main", per_page: 100 };
  if (run) options.head = `${repository.owner}:${run.head_branch}`;
  const number = Number(context.payload.inputs?.pull_request || 0);
  const prs = await github.paginate(github.rest.pulls.list, options);
  return prs.filter(pr => isDependabotPullRequest(pr, repository) &&
    (!run || pr.head.sha === run.head_sha) && (!number || pr.number === number))
    .map(pr => ({ number: pr.number, head: pr.head.sha }));
}

function parseDependencies(message, branch) {
  const parts = branch.split("/");
  const ecosystem = parts[1];
  const directory = ecosystem === "npm_and_yarn" ?
    NPM_DIRECTORIES.find(path => branch.startsWith(`dependabot/npm_and_yarn/${path}/`)) :
    { pip: ".", docker: parts[2], github_actions: "." }[ecosystem];
  if (!directory) return [];
  // Dependabot puts machine-readable update records in its signed commit trailer.
  // This reads only the scalar fields used by our policy and fails closed on an unknown format.
  const trailer = /^---\r?\nupdated-dependencies:\r?\n([\s\S]+?)^\.\.\.\s*$/m.exec(message)?.[1];
  if (!trailer) return [];
  const entries = trailer.trimEnd().split(/\r?\n(?=- dependency-name:)/);
  const dependencies = entries.map(entry => {
    const name = /^- dependency-name:\s*(?:"([^"\n]+)"|'([^'\n]+)'|([^\s"'\n]+))\s*$/m.exec(entry);
    if (!name) return null;
    return {
      dependencyName: name[1] || name[2] || name[3],
      packageEcosystem: ecosystem,
      directory,
      updateType: /^  update-type: (\S+)\s*$/m.exec(entry)?.[1] ?? "",
    };
  });
  return dependencies.some(dependency => dependency === null) ? [] : dependencies;
}

async function inspectCandidate({ github, repository, number, head }) {
  const options = { ...repository, pull_number: number, per_page: 100 };
  const { data: live } = await github.rest.pulls.get(options);
  if (live.head.sha !== head || live.draft || !isDependabotPullRequest(live, repository)) return null;
  const pr = {
    number: live.number,
    node_id: live.node_id,
    html_url: live.html_url,
    labels: live.labels?.map(({ name }) => ({ name })),
    base: { sha: live.base.sha, repo: { full_name: live.base.repo.full_name } },
    head: { sha: live.head.sha, ref: live.head.ref },
  };
  const [files, commits] = await Promise.all([
    github.paginate(github.rest.pulls.listFiles, options),
    github.paginate(github.rest.pulls.listCommits, options),
  ]);
  const first = commits[0];
  if (!first || commits.at(-1).sha !== head) return null;
  const signedBy = (commit, login) => commit.author?.login === login && commit.commit.verification?.verified === true;
  const dependencies = signedBy(first, BOT) ? parseDependencies(first.commit.message, pr.head.ref) : [];
  // App follow-ups are signed by GitHub. Legacy human or unsigned edits take the review path.
  const followupsAreTrusted = commits.slice(1).every(commit =>
    signedBy(commit, APP_BOT) && [LOCK_COMMIT, PREPARE_COMMIT].includes(commit.commit.message.split("\n")[0]));
  if (!dependencies.length || !followupsAreTrusted || !isDependencyOnlyUpdate(files, number)) {
    return { pr, manualReview: true };
  }
  const compiledLocks = commits.some(commit => commit.commit.message.split("\n")[0] === LOCK_COMMIT);
  return {
    pr,
    dependencies,
    needsLocks: files.some(file => file.filename === "pyproject.toml") && !compiledLocks,
    manualReview: false,
  };
}

async function classifyCandidate({ github, repository, candidate }) {
  if (candidate.manualReview) return { manualReview: true };
  const { pr, dependencies } = candidate;
  const alertState = await findOpenDependabotAlert({
    github, repository, pullNumber: pr.number, dependencies,
  });
  const disposition = await dependabotDisposition({ github, repository, pr, alertState });
  const eligible = alertState === "OPEN" ||
    dependencies.every(dependency => dependency.packageEcosystem !== "docker" && ROUTINE.has(dependency.updateType));
  return { ...disposition, eligible, manualReview: !eligible };
}

async function checksAreGreen(github, repository, pr) {
  const checks = await github.paginate(github.rest.checks.listForRef, {
    ...repository, ref: pr.head.sha, filter: "latest", per_page: 100,
  });
  return REQUIRED_CHECKS.every(name => {
    const matching = checks.filter(check => check.name === name && check.app?.slug === "github-actions");
    return matching.length > 0 && matching.every(check => check.conclusion === "success");
  });
}

async function applyCandidate({ github, repository, candidate, decision, lockContents, green }) {
  const { pr, needsLocks } = candidate;
  const { node } = await github.graphql(`
    query($id: ID!) {
      node(id: $id) {
        ... on PullRequest { headRefOid isInMergeQueue mergeStateStatus }
      }
    }`, { id: pr.node_id });
  if (!node || node.headRefOid !== pr.head.sha || node.isInMergeQueue) return "awaiting-queue";
  if (pr.labels?.some(label => label.name === "needs-review")) return "review";
  const review = async () => {
    await github.rest.issues.addLabels({ ...repository, issue_number: pr.number, labels: ["needs-review"] });
    return "review";
  };
  if (candidate.manualReview) return review();
  const additions = decision.addition ? [decision.addition] : [];
  if (needsLocks) {
    for (const path of LOCK_FILES) {
      const contents = lockContents[path];
      if (!contents?.length || contents.length > 2_000_000 || contents.includes(0)) {
        throw new Error(`Invalid generated ${path}`);
      }
      additions.push({ path, contents: contents.toString("base64") });
    }
  }
  if (additions.length) {
    await github.graphql(`
      mutation($input: CreateCommitOnBranchInput!) {
        createCommitOnBranch(input: $input) { commit { oid } }
      }`, {
      input: {
        branch: { repositoryNameWithOwner: pr.base.repo.full_name, branchName: pr.head.ref },
        expectedHeadOid: pr.head.sha,
        message: { headline: needsLocks ? LOCK_COMMIT : PREPARE_COMMIT },
        fileChanges: { additions },
      },
    });
    return "prepared";
  }
  if (decision.manualReview) return review();
  if (!decision.approved || !green) return "awaiting-checks";
  if (node.mergeStateStatus !== "CLEAN") return "awaiting-queue";
  await github.graphql(`
    mutation($input: EnqueuePullRequestInput!) {
      enqueuePullRequest(input: $input) { mergeQueueEntry { id } }
    }`, { input: { pullRequestId: pr.node_id, expectedHeadOid: pr.head.sha } });
  return "queued";
}

module.exports = { listCandidates, inspectCandidate, classifyCandidate, checksAreGreen, applyCandidate, LOCK_FILES };
