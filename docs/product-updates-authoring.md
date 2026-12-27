# Product Updates Authoring

`product-updates/` is the single, version-controlled source for approved
What's new entries and GitHub release summaries. The same entry prose is
bundled for the admin experience and rendered into a release body; do not keep
a second release-notes draft elsewhere.

## Copy Standard

Use General Writing with Humanizer for entry prose when those skills are available.
Calibrate against Jack's example: “See a user's effective access.” Apply this
standard regardless of skill availability: short concrete title, one or two
sentences stating the change, and a useful app link or screenshot. Cut background,
implementation inventories, promotional claims, repeated summaries, and generic
“review this update” instructions. Put necessary upgrade actions in the note.

Validation enforces at most 10 title words and 60 body words (100 for Security or
Action Required). Image markup and URL targets do not consume the body budget.
A word limit checks length, not quality: the human content review must also check
this standard and retain copy-review evidence in the existing review record.

Set `action_required: true` only when an affected customer must take a concrete
step to keep an existing setup working after the upgrade. Name that audience,
state the required step, and retain evidence of the incompatibility. Optional
settings choices, ordinary workflow guidance, stronger access controls, and
internal release-review tasks do not earn this label. Explain consequential
defaults plainly even when no action is required.

Use verified installation-relative routes for app links. All links in the app
notes open in a new tab. GitHub rendering keeps app-link labels as plain directions
because each installation has its own URL; it never invents a deployment URL.

## Customer-Facing Selection

Classify the PR from the current worktree before drafting copy or asking for
approval. Product Updates announce meaningful new user-facing features and
breaking changes. When a PR restores expected behavior, fixes an operational
defect, or handles routine hardening or maintenance, record `omit` with a
concrete reason and continue delivery without drafting announcement copy or
requesting approval. Examples include repairing numeric table filters,
correcting worker memory requests after an out-of-memory failure, and
returning a clear validation error when an input already fails in production.
These repairs are routine even when customers reported the defect.

Use `highlight` or `other` only for an eligible feature or breaking change.
Existing Fixed/Security categories remain supported for historical content;
they do not make routine repairs eligible for a new announcement. Separately
required security disclosures retain their release-review requirements.
Omitted PRs stay in the coverage ledger with a reason.

A required release notice can set `in_app: false` to keep detailed release-review
material out of the app feed. This does not omit its source, remove its release
body, bypass security review, or weaken the release gate. Necessary customer
upgrade steps stay visible in the appropriate note. Do not describe strengthened
access controls as an incident unless the evidence establishes an incident.

Use optional `pinned: true` only for an approved, high-priority overview or
upgrade guide that readers should see before the detailed entries. It appears
once at the top of both the GitHub release notes and in-app What's New, ahead of
Security, Action Required, and ordinary updates. Pinning is an ordering choice,
not a sticky viewport treatment or a separate announcement: it retains the
entry's UUID, sources, credits, visibility, and normal acknowledgment behavior.
Omit the field (or set it to `false`) for ordinary entries.
When a newer overview replaces an older one, unpin the older entry; do not
change either entry's UUID, add automatic expiration, or reset receipts.

## Agent Prompts

An entry can carry an `agent_prompt`: a reviewed, plain-text prompt an admin
copies into a coding agent that can reach their setup, so the agent does the work
the note describes. Add one for breaking changes, recommended upgrade steps, and
first-time setup of a new capability. Don't add one for ordinary features.

```json
"agent_prompt": "You are helping me with this Bifrost change: ..."
```

The prompt does not count toward the entry's word budget; it has its own limit of
400 words and is reviewed with the entry. Validation rejects raw HTML, backticks,
and links other than the Bifrost docs and `github.com/gobifrost`, and it requires
the phrase "wait for my confirmation" so the agent shows its plan before changing
anything. Never include secrets, installation-specific URLs, or instructions to
disable safety checks. State what the agent must be able to reach in the prompt
itself. Start from this template:

```text
You are helping me with this Bifrost change: <one sentence>.
You can reach: <what the agent needs, such as my docker-compose.yml and a shell>.
1. Inspect my current setup and report what applies to it.
2. Propose the exact changes, and wait for my confirmation.
3. Apply them, then verify with: <checks>.
Do not change anything unrelated, and stop if something does not match
what you expect.
```

What's New shows an Agent Prompt callout under the entry: "Copy this prompt to
have your coding agent help you with this change.", a copy button, and a chevron
that expands the prompt. Compact Fixed and Security entries and
`in_app: false` entries don't show it. The GitHub release renders the same heading
and sentence with the prompt in a collapsed `text` fence, which GitHub gives its
own copy button. Posting a prompt to Discord is a manual step.

## Before and during a pull request

Classify every landed change under its `pr:<number>` key (or `commit:<sha>` for
a direct commit). The disposition is the durable decision read by CI and the
merge queue; the PR template records the author’s proposal, but is never the
canonical classification.

Each disposition is its own file, so concurrent pull requests never edit the same
file. `product-updates/dispositions/pr-1234.json` holds the decision for `pr:1234`:
the file name is the key with `:` replaced by `-`, and the file repeats the exact
key first.

```json
{
  "key": "pr:1234",
  "classification": "omit",
  "entry_ids": [],
  "reason": "Internal CI work; no customer-facing change.",
  "review": {
    "status": "approved",
    "evidence": ["https://github.com/gobifrost/bifrost/pull/1234"]
  }
}
```

`product-updates/dispositions.json` holds only the ledger header
(`schema_version` and the `inventory` range) and has no `items` field. The tools
assemble the header and every file in `dispositions/` into one ledger before
schema validation, so `--dispositions product-updates/dispositions.json` still
names the whole ledger. A key that cannot round-trip through its file name, a file
whose key does not match its name, any other entry in `dispositions/`, or an
`items` field in the header fails validation.

- `highlight` points to one or more entry UUIDs in `entries/` for an eligible
  user-facing feature or breaking change.
- `other` records an eligible feature or breaking change concisely without a
  full entry.
- `omit` records the reason a PR is outside that announcement scope. Routine
  repairs and maintenance belong here; being user-visible alone is insufficient.
  Security-impacting updates still retain any required security review.

Open a **draft PR** to obtain its number and verified author. While it is a
draft, the Product Updates check reports a missing disposition or `review.status`
of `draft` as a pending notice. Invalid files, evidence, and entry references
still fail. Before marking ready, commit the numbered disposition. For
`omit`, record the reason and source evidence and continue delivery. For
`highlight` or `other`, record Jack’s approval of the exact announcement text
in the review evidence. A highlight also needs its referenced entries approved.

Dependabot opens its own PRs. The check reports a pending notice while trusted
maintenance prepares the numbered disposition for a same-repository Dependabot
PR. The maintenance workflow waits for a valid disposition and passing checks
on the prepared commit before submitting it to the queue.

Ready PRs otherwise run strict Product Updates validation.
The protected merge queue repeats strict validation for every PR in the candidate
before building its images. Repositories allowing direct PR merges must require
the **Product Updates** status check to enforce this at merge time. Draft checks
use a separate name so a draft result cannot satisfy that requirement.

Use one UUID for a feature spanning several PRs and list every required source
in its eligibility data. Editorial fixes retain that UUID and increase its
revision. A new feature or materially different breaking-change announcement
gets a new UUID. One primary area and type are required; `highlight`, `other`,
and `omit` are visibility decisions, not areas or types.

A pending source does not prevent structural validation or a development build.
The renderer withholds its highlight until every cited source and declared
prerequisite is present in the verified metadata and reachable from the build.
Land the approved summary or entry and its canonical disposition in the
original feature PR. The dev build combines the frozen inventory with verified
main history and the PRs in its exact merge candidate, so approved updates can
ship with the feature and remain in later builds. Verify the prepared image
bundle includes the approved updates. Refresh the cumulative inventory during
shared versioned release preparation. Approved landed portions of a pending
group appear as Other changes using their persisted summary or the verified PR
title.
Security and action-required sources cannot use this smaller-change treatment
for a release: their required canonical notice must be eligible.

Security disclosures and action-required or breaking updates require explicit
review evidence. Entry Markdown is reviewed prose, not generated at release
time. Assets live beneath the entry's asset directory, have useful alt text,
and must not contain executable HTML or embeds.

## Dependabot Maintenance

The trusted Dependabot workflow writes an `omit` disposition file onto
same-repository Dependabot branches when their diff contains only dependency
maintenance files.
This applies the existing customer-facing selection policy; it does not execute
PR code, replace a maintainer's disposition, or bypass CI. Major and Docker updates
retain their existing review policy.

Advisory updates retain `security_review: required` and the source PR as evidence.
They may land under the dependency security-update policy, but a formal release
still requires a reviewed canonical security notice. Routine dependency fixes do
not become individual in-app announcements.

## Local validation and previews

The deterministic tool never calls an LLM or GitHub. It uses the committed
inventory and verified metadata, so local and CI results agree:

```bash
python3 scripts/product_updates.py validate \
  --content-dir product-updates \
  --inventory product-updates/inventory.json \
  --dispositions product-updates/dispositions.json \
  --target "$(jq -r .target_ref product-updates/inventory.json)"

# Draft backfill prose is preview-only until its review status becomes approved.
python3 scripts/product_updates.py preview \
  --content-dir product-updates \
  --draft-dir product-updates/drafts/initial-backfill \
  --allow-draft \
  --inventory product-updates/inventory.json \
  --dispositions product-updates/dispositions.json \
  --target <frozen-40-character-sha> \
  --output /tmp/product-updates-preview.json
```

Do not pass `--allow-draft` to ordinary CI, image builds, candidates, or a
release. Draft content is useful for review and preview only; approval is a
durable review status, not a checked PR-template box.

## Preparing a release

Before a candidate or final tag, refresh the cumulative inventory without
dropping historical source metadata. Pass the previous final commit explicitly
to release-body preparation; it filters that cumulative ledger to the release
interval. Runtime image bundles retain all applicable approved entries. The target remains the applicability boundary; the later content ref is
only the commit that contains reviewed prose and assets.

```bash
PREVIOUS_FINAL=$(gh release list --limit 100 --json tagName,isDraft,isPrerelease,publishedAt \
  --jq '[.[] | select(.isDraft | not) | select(.isPrerelease | not)] | sort_by(.publishedAt) | last.tagName')
BASE=$(git rev-list -n1 "$PREVIOUS_FINAL")
LEDGER_BASE=$(jq -r .base_ref product-updates/inventory.json)
TARGET=$(git rev-parse HEAD)
python3 scripts/product_updates.py collect-inventory \
  --base "$LEDGER_BASE" --target "$TARGET" --repository gobifrost/bifrost \
  --output product-updates/inventory.json

# Review and approve the resulting dispositions and entries before preparing.
TARGET=$(jq -r .target_ref product-updates/inventory.json)
CONTENT_REF=$(git rev-parse HEAD)
python3 scripts/product_updates.py validate \
  --content-dir product-updates \
  --inventory product-updates/inventory.json \
  --dispositions product-updates/dispositions.json \
  --target "$TARGET"
./scripts/prepare-release-body.sh vX.Y.Z "$BASE" "$TARGET" "$CONTENT_REF" \
  product-updates/release-bodies/vX.Y.Z.md
```

`prepare-release-body.sh` verifies the persisted `release-review.json`: every
covered source disposition is approved, highlight sources have approved
canonical entries, and security/action-required sources retain corresponding
entry material. It also requires reviewed CVE and breaking-change findings,
including an explicit `None in this release` finding where applicable.

Review and commit the generated body before creating the tag. The release
workflow publishes that exact body alongside the existing Docker, type-stub,
and signed-artifact material. `./scripts/release-check.sh vX.Y.Z
--release-body product-updates/release-bodies/vX.Y.Z.md` rejects a missing,
untracked, or stale body; the release skill contains the full release gate.

The curated initial backfill is approved for in-app delivery. Formal publication
still requires the separate release security/CVE and breaking-change review.
Unapproved or staged entries remain excluded from ordinary image builds.

## Runtime Delivery and Receipts

All image channels deliver their applicable approved feed, including `:dev`.
`scripts.prepare_product_updates_image` prepares the immutable API bundle and
static screenshots before image packaging. The running bundle is the visibility
boundary; retained receipts never expose content absent from that image.
Authenticated platform admins automatically acknowledge displayed UUIDs using
server-owned receipts. Revising an entry or moving it to a stable release keeps
that receipt. Fetching a feed alone does not acknowledge it.
