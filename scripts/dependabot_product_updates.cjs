// Executed only from the protected default-branch checkout.
const LEDGER = "product-updates/dispositions.json";
// One file per disposition key, so concurrent PRs never edit the same file.
const ITEMS = "product-updates/dispositions";
const DEPENDENCY_FILES = new Set([
  "pyproject.toml", "requirements.lock", "requirements-dev.lock", "requirements-piptools.lock",
  "client/package.json", "client/package-lock.json",
  "scripts/docs/package.json", "scripts/docs/package-lock.json",
  "api/src/services/app_compiler/package.json",
  "api/src/services/app_compiler/package-lock.json",
  "api/Dockerfile", "api/Dockerfile.dev", "client/Dockerfile", "client/Dockerfile.dev",
]);

function isActionPinUpdate(file) {
  if (typeof file.patch !== "string") return false;
  const removed = [], added = [];
  for (const line of file.patch.split("\n")) {
    if (!line.startsWith("+") && !line.startsWith("-")) continue;
    const match = line.slice(1).match(/^\s*(?:-\s*)?uses:\s*(\S+@)[a-f0-9]{40}(?:\s+#.*)?\s*$/);
    if (!match) return false;
    (line.startsWith("+") ? added : removed).push(match[1]);
  }
  return added.length > 0 && JSON.stringify(added) === JSON.stringify(removed);
}

function isPlaywrightImagePinUpdate(file) {
  if (file.status !== "modified" || file.additions !== 1 || file.deletions !== 1 ||
      typeof file.patch !== "string") return false;
  const lines = file.patch.split("\n");
  const pin = /^FROM mcr\.microsoft\.com\/playwright:v\d+\.\d+\.\d+-jammy@sha256:[a-f0-9]{64}$/;
  return ["-", "+"].every(prefix => {
    const changed = lines.filter(line => line.startsWith(prefix));
    return changed.length === 1 && pin.test(changed[0].slice(1));
  });
}

function isDependabotPullRequest(pr, repository) {
  const fullName = `${repository.owner}/${repository.repo}`;
  return pr.state === "open" && pr.base.ref === "main" &&
    pr.user.login === "dependabot[bot]" && pr.user.type === "Bot" &&
    pr.base.repo.full_name === fullName && pr.head.repo?.full_name === fullName &&
    pr.head.ref.startsWith("dependabot/");
}

function isDependencyOnlyUpdate(files, number) {
  const itemPath = `${ITEMS}/pr-${number}.json`;
  const isDependencyFile = file =>
    DEPENDENCY_FILES.has(file.filename) ||
    (file.filename === "client/Dockerfile.playwright" && isPlaywrightImagePinUpdate(file)) ||
    (/^\.github\/workflows\/[^/]+\.ya?ml$/.test(file.filename) && isActionPinUpdate(file));
  return files.some(isDependencyFile) &&
    files.every(file => file.status !== "renamed" && (
      file.filename === LEDGER || file.filename === itemPath || isDependencyFile(file)
    ));
}

async function readLedgerFile(github, repository, path, ref) {
  const { data: file } = await github.rest.repos.getContent({ ...repository, path, ref });
  if (file.type !== "file" || file.encoding !== "base64") throw new Error("Canonical disposition ledger is unavailable");
  return JSON.parse(Buffer.from(file.content, "base64").toString("utf8"));
}

async function dependabotDisposition({ github, repository, pr, alertState }) {
  if (!["", "OPEN", "FIXED", "DISMISSED"].includes(alertState)) {
    throw new Error("Unknown Dependabot advisory state");
  }
  const key = `pr:${pr.number}`;
  const itemPath = `${ITEMS}/pr-${pr.number}.json`;
  const ledger = await readLedgerFile(github, repository, LEDGER, pr.head.sha);
  if (ledger.schema_version !== 1 || Object.hasOwn(ledger, "items")) {
    throw new Error("Invalid canonical disposition ledger");
  }
  try {
    const existing = await readLedgerFile(github, repository, itemPath, pr.head.sha);
    if (existing.key !== key) throw new Error(`${itemPath} does not hold ${key}`);
    return { approved: existing.review?.status === "approved" };
  } catch (error) {
    // A missing file is the only condition that permits creating a disposition.
    if (error.status !== 404) throw error;
  }
  const item = {
    key,
    classification: "omit",
    entry_ids: [],
    review: {
      status: "approved",
      evidence: [pr.html_url, `https://github.com/${repository.owner}/${repository.repo}/blob/${pr.base.sha}/docs/product-updates-authoring.md`],
    },
    reason: "Dependabot dependency maintenance; omitted under the repository's customer-facing selection policy. CI and dependency security review remain required.",
    ...(alertState === "OPEN" ? { security_review: { status: "required", review_ref: pr.html_url } } : {}),
  };
  return {
    approved: false,
    addition: { path: itemPath, contents: Buffer.from(`${JSON.stringify(item, null, 2)}\n`).toString("base64") },
  };
}

module.exports = { isDependabotPullRequest, isDependencyOnlyUpdate, dependabotDisposition };
