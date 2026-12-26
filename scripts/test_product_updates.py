"""Contract tests for the deterministic product-update toolchain."""

import json
import os
import subprocess
import shutil
import sys
import tempfile
import unittest
from contextlib import chdir
from unittest.mock import patch
from pathlib import Path

from scripts import product_updates
from scripts.prepare_product_updates_image import prepare
from scripts.product_updates_build_sources import _queue_author_matches, collect, git


BASE = "a" * 40
TARGET = "b" * 40
COMMIT = "c" * 40
ENTRY_ID = "11111111-1111-4111-8111-111111111111"
# The single-file ledger as it stood before items moved to one file each. The
# live ledger changes with every PR, so the round-trip pins this frozen copy.
PRE_SPLIT_LEDGER = (
    Path(__file__).parent / "testdata" / "product_updates_dispositions_pre_split.json"
)


class ProductUpdatesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.content = self.root / "product-updates"
        (self.content / "entries").mkdir(parents=True)
        shutil.copyfile(
            Path(__file__).parent.parent / "product-updates" / "schema.json",
            self.content / "schema.json",
        )
        (self.content / "assets" / ENTRY_ID).mkdir(parents=True)
        (self.content / "assets" / ENTRY_ID / "screen.png").write_bytes(b"png")
        self.inventory = self.content / "inventory.json"
        self.dispositions = self.content / "dispositions.json"
        self._write_json(self.inventory, self.inventory_data())
        self.write_dispositions(self.disposition_data())
        self.write_entry()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def inventory_data(self) -> dict:
        return {
            "schema_version": 1,
            "repository": "gobifrost/bifrost",
            "base_ref": BASE,
            "target_ref": TARGET,
            "collected_at": "2026-10-06T12:00:00Z",
            "source_ref": "https://api.github.com/repos/gobifrost/bifrost/compare/base...target",
            "commits": [{"sha": COMMIT, "subject": "Useful change", "prs": [10]}],
            "prs": [
                {
                    "number": 10,
                    "title": "Useful change",
                    "url": "https://github.com/gobifrost/bifrost/pull/10",
                    "author": {"login": "octocat", "type": "User"},
                    "merged_at": "2026-10-05T12:00:00Z",
                    "merge_commit": COMMIT,
                    "metadata_ref": "https://api.github.com/repos/gobifrost/bifrost/pulls/10",
                    "contributions": [
                        {
                            "login": "helper",
                            "profile_url": "https://github.com/helper",
                            "source_pr": 10,
                            "role": "original implementation",
                            "evidence_ref": "https://github.com/gobifrost/bifrost/pull/9",
                        }
                    ],
                }
            ],
        }

    def disposition_data(self) -> dict:
        return {
            "schema_version": 1,
            "inventory": {"base_ref": BASE, "target_ref": TARGET},
            "items": {
                "pr:10": {
                    "classification": "highlight",
                    "entry_ids": [ENTRY_ID],
                    "review": {"status": "approved", "evidence": ["product review"]},
                    "security_review": {"status": "not_required"},
                }
            },
        }

    def entry_data(self) -> dict:
        return {
            "id": ENTRY_ID,
            "revision": 1,
            "published_at": "2026-10-06T12:00:00Z",
            "title": "Useful Change",
            "visibility": "highlight",
            "area": "Platform",
            "type": "Improved",
            "action_required": False,
            "security_review": {"status": "not_required"},
            "sources": [{"pr": 10, "commit": COMMIT}],
            "eligibility": {"requires_prs": [10], "requires_commits": [COMMIT]},
            "assets": [
                {
                    "path": f"assets/{ENTRY_ID}/screen.png",
                    "alt": "The useful setting",
                    "caption": "A setting",
                }
            ],
            "review": {"status": "approved", "evidence": ["product review"]},
        }

    def write_entry(
        self, data: dict | None = None, body: str = "Approved **Markdown**."
    ) -> None:
        data = data or self.entry_data()
        (self.content / "entries" / f"{data['id']}.md").write_text(
            f"---json\n{json.dumps(data, indent=2)}\n---\n{body}\n", encoding="utf-8"
        )

    @staticmethod
    def _write_json(path: Path, data: dict) -> None:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def write_dispositions(self, data: dict) -> None:
        """Write the canonical layout: a header plus one file per item."""
        shutil.rmtree(self.content / "dispositions", ignore_errors=True)
        self.write_item_files(data["items"])
        self._write_json(
            self.dispositions,
            {name: value for name, value in data.items() if name != "items"},
        )

    def write_item_files(self, items: dict) -> Path:
        """Write each disposition to its own file beside the ledger header."""
        directory = self.content / "dispositions"
        directory.mkdir(exist_ok=True)
        for key, item in items.items():
            self._write_json(
                directory / product_updates.disposition_file_name(key),
                {"key": key, **item},
            )
        return directory

    def other_item(self) -> dict:
        return {
            "classification": "omit",
            "entry_ids": [],
            "reason": "Internal CI work",
            "review": {"status": "approved", "evidence": ["review"]},
        }

    def test_candidate_includes_approved_updates_and_retains_them_after_merge(
        self,
    ) -> None:
        self.write_entry(
            {
                **self.entry_data(),
                "sources": [{"pr": 10}],
                "eligibility": {"requires_prs": [10], "requires_commits": []},
            }
        )
        (self.root / "api").mkdir()
        with chdir(self.root):
            git("init", "--quiet")
            git("config", "user.name", "Product Updates test")
            git("config", "user.email", "product-updates@example.invalid")
            git("commit", "--quiet", "--allow-empty", "-m", "Baseline")
            baseline = git("rev-parse", "HEAD")
            frozen = {
                **self.inventory_data(),
                "base_ref": baseline,
                "target_ref": baseline,
                "commits": [],
                "prs": [],
            }
            self._write_json(self.inventory, frozen)
            git("add", "product-updates/inventory.json")
            git("commit", "--quiet", "-m", "Freeze inventory")
            base = git("rev-parse", "HEAD")
            dispositions = self.disposition_data()
            dispositions["inventory"] = {"base_ref": baseline, "target_ref": baseline}
            dispositions["items"]["commit:" + base] = {
                "classification": "omit",
                "entry_ids": [],
                "review": {"status": "approved", "evidence": ["product review"]},
                "reason": "Inventory maintenance",
            }
            dispositions["items"]["pr:11"] = {
                "classification": "other",
                "entry_ids": [],
                "summary": "Approved alternate sign-in.",
                "review": {"status": "approved", "evidence": ["product review"]},
            }
            dispositions["items"]["pr:12"] = {
                "classification": "omit",
                "entry_ids": [],
                "review": {"status": "approved", "evidence": ["product review"]},
                "reason": "Maintenance",
            }
            self.write_dispositions(dispositions)
            git("commit", "--quiet", "--allow-empty", "-m", "Earlier queue entry")
            synthetic_base = git("rev-parse", "HEAD")
            git("commit", "--quiet", "--allow-empty", "-m", "Merge updates")
            first = git("rev-parse", "HEAD")
            first_queued = [
                {key: row[key] for key in ("number", "title", "url", "author")}
                for row in self.inventory_data()["prs"]
            ]
            first_queued.append(
                {
                    **first_queued[0],
                    "number": 11,
                    "title": "Alternate sign-in",
                    "url": "https://github.com/gobifrost/bifrost/pull/11",
                }
            )
            internal_commit = {"sha": base, "subject": "Freeze inventory", "prs": []}

            def metadata(
                target: str,
                queue_base: str,
                queued: list,
                landed_commits: list,
                landed_prs: list,
            ) -> dict:
                return {
                    "merge_group": {
                        "head_sha": target,
                        "base_sha": queue_base,
                        "landed_base_sha": queue_base,
                        "base_ref": "refs/heads/main",
                        "pull_requests": [
                            {
                                "number": row["number"],
                                "user": {"login": row["author"]["login"]},
                            }
                            for row in queued
                        ],
                    },
                    "landed": {
                        **frozen,
                        "target_ref": queue_base,
                        "commits": landed_commits,
                        "prs": landed_prs,
                    },
                    "queued": queued,
                }

            sources = self.root / "build-sources.json"
            evidence = metadata(first, base, first_queued, [internal_commit], [])
            evidence["merge_group"]["base_sha"] = synthetic_base
            self._write_json(sources, evidence)
            first_bundle = prepare(self.root, first, sources=sources)
            self.assertEqual(
                [entry["id"] for entry in first_bundle["entries"]], [ENTRY_ID]
            )
            self.assertEqual(
                [
                    (item["source"], item["title"])
                    for item in first_bundle["other_changes"]
                ],
                [("pr:11", "Approved alternate sign-in.")],
            )
            frozen_bundle = prepare(self.root, baseline)
            self.assertEqual(frozen_bundle["entries"], [])
            self.assertEqual(frozen_bundle["other_changes"], [])

            git("reset", "--hard", base)
            git("commit", "--quiet", "--allow-empty", "-m", "Updates landed")
            first = git("rev-parse", "HEAD")
            git("commit", "--quiet", "--allow-empty", "-m", "Next merge")
            second = git("rev-parse", "HEAD")
            landed_prs = [
                {
                    **row,
                    "merge_commit": first,
                    "merged_at": "2026-10-06T12:00:00Z",
                    "metadata_ref": f"https://api.github.com/repos/gobifrost/bifrost/pulls/{row['number']}",
                }
                for row in first_queued
            ]
            evidence = metadata(
                second,
                first,
                [
                    {
                        **first_queued[0],
                        "number": 12,
                        "author": {"login": "dependabot[bot]", "type": "Bot"},
                    }
                ],
                [
                    internal_commit,
                    {"sha": first, "subject": "Merge updates", "prs": [10, 11]},
                ],
                landed_prs,
            )
            evidence["merge_group"]["pull_requests"][0]["user"]["login"] = "dependabot"
            self._write_json(sources, evidence)
            second_bundle = prepare(self.root, second, sources=sources)
            self.assertEqual(second_bundle["entries"], first_bundle["entries"])
            self.assertEqual(
                second_bundle["other_changes"], first_bundle["other_changes"]
            )

            with self.assertRaisesRegex(
                ValueError, "does not describe this main candidate"
            ):
                prepare(self.root, first, sources=sources)
            evidence["landed"]["prs"][0]["merge_commit"] = base
            self._write_json(sources, evidence)
            with self.assertRaisesRegex(
                ValueError, "lack exact merge-commit associations"
            ):
                prepare(self.root, second, sources=sources)

    def test_queue_predecessor_lands_during_collection(self) -> None:
        repo = "gobifrost/bifrost"
        group = {
            "head_sha": TARGET,
            "base_ref": "refs/heads/main",
            "landed_base_sha": BASE,
            "pull_requests": [{"number": 11, "user": {"login": "dev"}}],
        }
        pr = {
            "number": 11, "title": "Earlier fix", "html_url": "https://example.org/11",
            "base": {"ref": "main", "repo": {"full_name": repo}},
            "user": {"login": "dev", "type": "User"},
            "state": "closed", "merged": True, "merge_commit_sha": COMMIT,
        }
        module = "scripts.product_updates_build_sources"
        frozen = json.dumps({"target_ref": BASE, "repository": repo})
        with (
            patch(f"{module}.require_ancestor"),
            patch(f"{module}.collect_inventory", return_value={"prs": []}),
            patch(f"{module}.git") as git_read,
            patch(f"{module}.subprocess.check_output") as api,
        ):
            git_read.side_effect = lambda *args: frozen if args[0] == "show" else f"{TARGET}\n{COMMIT}"
            api.return_value = json.dumps(pr)
            result = collect({"merge_group": group}, repo, TARGET)
            git_read.assert_called_with("rev-list", "--first-parent", f"{BASE}..{TARGET}")
            self.assertEqual([row["number"] for row in result["queued"]], [11])
            self.assertEqual(result["landed"]["prs"], [])
            for change in (
                {"merged": False}, {"merge_commit_sha": BASE},
                {"merge_commit_sha": "d" * 40}, {"merge_commit_sha": None},
                {"user": {"login": "other", "type": "User"}},
            ):
                api.return_value = json.dumps(pr | change)
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "changed"):
                    collect({"merge_group": group}, repo, TARGET)

    def test_queue_author_suffix_requires_a_matching_rest_bot(self) -> None:
        for author in (
            {"login": "dependabot[bot]", "type": "User"},
            {"login": "other[bot]", "type": "Bot"},
        ):
            with self.subTest(author=author):
                self.assertFalse(_queue_author_matches("dependabot", author))

    def test_bundle_is_stable_eligible_and_uses_cached_verified_credits(self) -> None:
        first = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        second = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )

        self.assertEqual(first, second)
        self.assertEqual([ENTRY_ID], [entry["id"] for entry in first["entries"]])
        self.assertEqual(
            "/product-updates/assets/11111111-1111-4111-8111-111111111111/screen.png",
            first["entries"][0]["assets"][0]["url"],
        )
        self.assertEqual(
            {"octocat", "helper"},
            {c["login"] for c in first["entries"][0]["contributors"]},
        )

    def test_inventory_refresh_preserves_reviewed_extra_credit_for_the_same_merge(
        self,
    ) -> None:
        prior = self.inventory_data()
        refreshed = self.inventory_data()
        del refreshed["prs"][0]["contributions"]
        product_updates.retain_contribution_evidence(refreshed, prior)
        self.assertEqual(
            prior["prs"][0]["contributions"], refreshed["prs"][0]["contributions"]
        )
        refreshed["prs"][0].pop("contributions")
        refreshed["prs"][0]["merge_commit"] = "d" * 40
        product_updates.retain_contribution_evidence(refreshed, prior)
        self.assertNotIn("contributions", refreshed["prs"][0])

    def test_image_history_retains_entries_excluded_from_a_later_release(self) -> None:
        (self.root / "api").mkdir()
        history = prepare(self.root, TARGET)
        release = product_updates.build_bundle(
            self.content,
            self.inventory,
            self.dispositions,
            TARGET,
            "/product-updates/",
            base=COMMIT,
        )
        self.assertEqual([ENTRY_ID], [entry["id"] for entry in history["entries"]])
        self.assertEqual([], release["entries"])
        self.assertEqual(
            b"png",
            (
                self.root
                / "client/public"
                / history["entries"][0]["assets"][0]["url"].lstrip("/")
            ).read_bytes(),
        )
        self.assertEqual(
            history,
            json.loads((self.root / "api/product-updates.bundle.json").read_text()),
        )

    def test_coverage_reconciles_every_cached_landed_item_once(self) -> None:
        report = product_updates.coverage_report(
            product_updates.read_json(self.inventory),
            product_updates.load_dispositions(self.dispositions),
            [self.entry_data()],
        )

        self.assertEqual([], report["unclassified"])
        self.assertEqual([], report["unrepresented_highlights"])
        self.assertEqual([], report["uncovered_commits"])

    def test_each_pr_disposition_is_its_own_file(self) -> None:
        data = self.disposition_data()
        data["items"]["pr:11"] = self.other_item()
        self.write_dispositions(data)
        directory = self.content / "dispositions"

        self.assertEqual(
            ["pr-10.json", "pr-11.json"],
            sorted(path.name for path in directory.iterdir()),
        )
        self.assertEqual(
            {"key": "pr:11", **data["items"]["pr:11"]},
            json.loads((directory / "pr-11.json").read_text(encoding="utf-8")),
        )
        self.assertNotIn("items", json.loads(self.dispositions.read_text()))
        self.assertEqual(data, product_updates.load_dispositions(self.dispositions))

    def test_per_item_layout_assembles_the_pre_split_ledger(self) -> None:
        original = json.loads(PRE_SPLIT_LEDGER.read_text(encoding="utf-8"))
        self.write_dispositions(original)

        self.assertEqual(original, product_updates.load_dispositions(self.dispositions))

    def test_ledger_header_rejects_inline_items(self) -> None:
        self._write_json(self.dispositions, self.disposition_data())
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertEqual(1, len(errors))
        self.assertIn("items belong in", errors[0])

    def test_disposition_keys_map_to_distinct_safe_file_names(self) -> None:
        self.assertEqual(
            f"commit-{COMMIT}.json",
            product_updates.disposition_file_name(f"commit:{COMMIT}"),
        )
        for key in ("pr-10", "../pr:10", "pr:10/escape", "pr:", ""):
            with self.assertRaises(ValueError):
                product_updates.disposition_file_name(key)

    def test_misnamed_item_file_fails(self) -> None:
        directory = self.write_item_files({"pr:11": self.other_item()})
        (directory / "pr-11.json").rename(directory / "pr-12.json")
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertEqual(1, len(errors))
        self.assertIn("pr-12.json: key must match the file name", errors[0])

    def test_stray_entries_in_the_disposition_directory_fail(self) -> None:
        strays = {
            "orphan.txt": lambda path: path.write_text("{}\n"),
            "PR-12.JSON": lambda path: path.write_text("{}\n"),
            "pr-12.json.bak": lambda path: path.write_text("{}\n"),
            ".gitkeep": lambda path: path.write_text(""),
            "pr-12.json": lambda path: path.mkdir(),
            "nested": lambda path: path.mkdir(),
            "pr-13.json": lambda path: path.symlink_to(path.parent / "pr-11.json"),
        }
        for name, create in strays.items():
            with self.subTest(name=name):
                directory = self.content / "dispositions"
                shutil.rmtree(directory, ignore_errors=True)
                self.write_item_files({"pr:11": self.other_item()})
                create(directory / name)
                errors = product_updates.validate_content(
                    self.content, self.inventory, self.dispositions, TARGET
                )
                self.assertEqual(1, len(errors))
                self.assertIn(
                    f"{name}: only <key>.json disposition files belong", errors[0]
                )

    def test_malformed_item_file_fails(self) -> None:
        directory = self.write_item_files({"pr:11": self.other_item()})
        (directory / "pr-11.json").write_text('{"key": "pr:11",\n')
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertEqual(1, len(errors))
        self.assertIn("pr-11.json: invalid JSON", errors[0])

    def test_disposition_directory_must_be_a_directory(self) -> None:
        shutil.rmtree(self.content / "dispositions")
        (self.content / "dispositions").write_text("{}\n")
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertEqual(1, len(errors))
        self.assertIn("must be a directory of disposition files", errors[0])

    def test_build_target_may_be_a_real_git_descendant_of_the_frozen_range(
        self,
    ) -> None:
        repository = self.root / "git"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        refs = []
        for subject in ("base", "landed", "later build"):
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.email=test@example.com",
                    "-c",
                    "user.name=Test",
                    "commit",
                    "-q",
                    "--allow-empty",
                    "-m",
                    subject,
                ],
                cwd=repository,
                check=True,
            )
            refs.append(
                subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=repository, text=True
                ).strip()
            )
        inventory = self.inventory_data()
        inventory.update(base_ref=refs[0], target_ref=refs[1])
        inventory["commits"][0]["sha"] = refs[1]
        inventory["prs"][0]["merge_commit"] = refs[1]
        self._write_json(self.inventory, inventory)
        disposition = self.disposition_data()
        disposition["inventory"] = {"base_ref": refs[0], "target_ref": refs[1]}
        self.write_dispositions(disposition)
        entry = self.entry_data()
        entry["sources"][0]["commit"] = refs[1]
        entry["eligibility"]["requires_commits"] = [refs[1]]
        self.write_entry(entry)
        previous_directory = Path.cwd()
        try:
            os.chdir(repository)
            self.assertEqual(
                [],
                product_updates.validate_content(
                    self.content, self.inventory, self.dispositions, refs[2]
                ),
            )
            errors = product_updates.validate_content(
                self.content, self.inventory, self.dispositions, "f" * 40
            )
            self.assertTrue(any("verified descendant" in error for error in errors))
        finally:
            os.chdir(previous_directory)

    def test_each_associated_pr_needs_its_own_disposition(self) -> None:
        inventory = self.inventory_data()
        inventory["commits"][0]["prs"].append(11)
        report = product_updates.coverage_report(
            inventory, self.disposition_data(), [self.entry_data()]
        )
        self.assertEqual(["pr:11"], report["unclassified"])
        self.assertEqual([COMMIT], report["uncovered_commits"])

    def test_duplicate_entry_identity_is_rejected(self) -> None:
        source = self.content / "entries" / f"{ENTRY_ID}.md"
        shutil.copyfile(source, source.with_name("duplicate.md"))
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertTrue(any("duplicate entry id" in error for error in errors))

    def test_external_schema_references_cannot_trigger_network_resolution(self) -> None:
        path = self.content / "schema.json"
        schema = json.loads(path.read_text())
        schema["$defs"]["entry"]["properties"]["title"] = {
            "$ref": "https://example.com/untrusted-schema"
        }
        self._write_json(path, schema)
        errors = product_updates.schema_errors(
            path, "entry", self.entry_data(), "entry"
        )
        self.assertTrue(any("external $ref" in error for error in errors))

    def test_requires_all_sources_and_approved_review(self) -> None:
        data = self.entry_data()
        data["eligibility"]["requires_prs"].append(11)
        (self.content / "entries" / f"{ENTRY_ID}.md").unlink()
        self.write_entry(data)

        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )

        self.assertEqual([], errors)
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertEqual([], bundle["entries"])
        self.assertEqual(
            ["pr:10"], [item["source"] for item in bundle["other_changes"]]
        )

    def test_uncached_cited_source_is_withheld_even_without_declared_prerequisite(
        self,
    ) -> None:
        data = self.entry_data()
        data["sources"].append({"pr": 11})
        self.write_entry(data)
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertEqual([], bundle["entries"])
        self.assertEqual(1, len(bundle["other_changes"]))

    def test_canonical_other_disposition_prevents_duplicate_highlight(self) -> None:
        data = self.disposition_data()
        data["items"]["pr:10"].update(
            classification="other", entry_ids=[], summary="Reviewed smaller change"
        )
        self.write_dispositions(data)
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertEqual([], bundle["entries"])
        self.assertEqual("Reviewed smaller change", bundle["other_changes"][0]["title"])

    def test_draft_source_review_withholds_approved_entry(self) -> None:
        data = self.disposition_data()
        data["items"]["pr:10"]["review"]["status"] = "draft"
        self.write_dispositions(data)
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertEqual([], bundle["entries"])
        self.assertEqual([], bundle["other_changes"])

    def test_rejects_verbose_notes(self) -> None:
        self.write_entry(body="word " * 61)
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertTrue(any("exceeds 60 words" in error for error in errors))

    def test_release_only_notice_remains_in_release_material(self) -> None:
        data = self.entry_data()
        data["in_app"] = False
        self.write_entry(data, "A required release notice.")
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertFalse(bundle["entries"][0]["in_app"])
        rendered = product_updates.render_release(
            bundle, f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/"
        )
        self.assertIn("A required release notice.", rendered)

    def test_pinned_entry_is_preserved_and_rendered_once_before_all_normal_sections(
        self,
    ) -> None:
        data = self.entry_data()
        data["pinned"] = True
        data["title"] = "Important upgrade guidance"
        self.write_entry(data, "Follow these upgrade steps first.")
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        pinned = bundle["entries"][0]
        ordinary = {
            **pinned,
            "id": "22222222-2222-4222-8222-222222222222",
            "title": "A newer ordinary update",
            "published_at": "2026-10-07T12:00:00Z",
            "pinned": False,
        }
        security = {
            **ordinary,
            "id": "33333333-3333-4333-8333-333333333333",
            "title": "Security detail",
            "type": "Security",
        }

        rendered = product_updates.render_release(
            {**bundle, "entries": [ordinary, security, pinned]},
            f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/",
        )

        self.assertTrue(pinned["pinned"])
        self.assertEqual(1, rendered.count("### Important upgrade guidance"))
        self.assertLess(
            rendered.index("### Important upgrade guidance"),
            rendered.index("## Security"),
        )
        self.assertLess(
            rendered.index("### Important upgrade guidance"),
            rendered.index("## What's New"),
        )
        self.assertIn("### A newer ordinary update", rendered)
        self.assertIn("### Security detail", rendered)
        self.assertIn("Credits: [helper](https://github.com/helper) (#10)", rendered)

    def test_release_uses_app_link_labels_without_inventing_a_deployment_url(
        self,
    ) -> None:
        self.write_entry(body="See effective access. [Open Users](/users)")
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        rendered = product_updates.render_release(
            bundle, f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/"
        )
        self.assertIn("**Open Users** (in Bifrost)", rendered)
        self.assertNotIn("](/users)", rendered)

    def test_rejects_unsafe_assets_and_unreviewed_security_updates(self) -> None:
        data = self.entry_data()
        data["assets"][0]["path"] = "../escape.svg"
        data["type"] = "Security"
        data["security_review"] = {"status": "not_required"}
        (self.content / "entries" / f"{ENTRY_ID}.md").unlink()
        self.write_entry(data, "<script>alert(1)</script>")

        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )

        self.assertTrue(any("unsafe asset path" in error for error in errors))
        self.assertTrue(
            any("Security entries require explicit review" in error for error in errors)
        )
        self.assertTrue(any("raw HTML" in error for error in errors))

    def test_release_render_uses_pinned_assets_and_excludes_owner_and_bots_from_rollup(
        self,
    ) -> None:
        inventory = self.inventory_data()
        inventory["prs"][0]["author"] = {"login": "jackmusick", "type": "User"}
        inventory["prs"][0]["contributions"].append(
            {
                "login": "dependabot[bot]",
                "profile_url": "https://github.com/apps/dependabot",
                "source_pr": 10,
                "evidence_ref": "https://github.com/gobifrost/bifrost/pull/10",
            }
        )
        self._write_json(self.inventory, inventory)
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )

        body = product_updates.render_release(
            bundle, f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/"
        )

        self.assertIn(
            f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/product-updates/assets/",
            body,
        )
        self.assertNotIn("](/product-updates/assets/", body)
        self.assertIn("[helper](https://github.com/helper)", body)
        self.assertNotIn("jackmusick", body)
        self.assertNotIn("dependabot", body)

    def test_markdown_cannot_link_an_undeclared_image(self) -> None:
        self.write_entry(body="![Untracked image](../private.png)")
        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )
        self.assertTrue(any("declared local asset" in error for error in errors))

    def test_event_scope_requires_a_canonical_disposition_for_each_pr(self) -> None:
        errors, _ = product_updates.validate_event(
            {"pull_request": {"number": 10}},
            product_updates.load_dispositions(self.dispositions),
        )
        self.assertEqual([], errors)
        errors, _ = product_updates.validate_event(
            {"merge_group": {"pull_requests": [{"number": 10}, {"number": 11}]}},
            product_updates.load_dispositions(self.dispositions),
        )
        self.assertEqual(1, len(errors))
        self.assertIn("missing canonical disposition for pr:11", errors[0])
        self.assertIn("product-updates/dispositions/pr-11.json", errors[0])

    def test_event_accepts_active_premerge_highlight_with_verified_author(self) -> None:
        entry = self.entry_data()
        entry["contributors"] = [
            {
                "login": "octocat",
                "profile_url": "https://github.com/octocat",
                "source_pr": 10,
            }
        ]
        errors, _ = product_updates.validate_event(
            {"pull_request": {"number": 10, "user": {"login": "octocat"}}},
            product_updates.load_dispositions(self.dispositions),
            [entry],
        )
        self.assertEqual([], errors)
        errors, _ = product_updates.validate_event(
            {"pull_request": {"number": 10, "user": {"login": "wrong"}}},
            product_updates.load_dispositions(self.dispositions),
            [entry],
        )
        self.assertTrue(any("verified event author" in error for error in errors))

    def test_draft_missing_disposition_is_an_actionable_cli_notice(self) -> None:
        event = self.root / "event.json"
        self._write_json(event, {
            "action": "opened",
            "pull_request": {"number": 11, "state": "open", "draft": True, "merged": False},
        })
        command = [
            sys.executable, product_updates.__file__, "validate-event",
            "--event-path", str(event),
            "--content-dir", str(self.content), "--dispositions", str(self.dispositions),
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("::notice title=Product Updates pending::", result.stdout)
        self.assertIn("product-updates/dispositions/pr-11.json", result.stdout)
        self.assertIn("before marking ready", result.stdout)

        # An absent record must never turn malformed candidate content green.
        self.write_entry(body="<script>invalid</script>")
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("raw HTML", result.stderr)

    def test_only_an_open_draft_can_defer_a_missing_disposition(self) -> None:
        for action, fields in [
            ("ready_for_review", {"state": "open", "draft": False}),
            ("opened", {"state": "open", "draft": False}),
            ("synchronize", {"state": "open"}),
            ("closed", {"state": "closed", "draft": True, "merged": True}),
        ]:
            with self.subTest(action=action):
                errors, notices = product_updates.validate_event(
                    {"action": action, "pull_request": {"number": 11, **fields}},
                    self.disposition_data(),
                )
                self.assertEqual(1, len(errors))
                self.assertIn("missing canonical disposition for pr:11", errors[0])
                self.assertEqual([], notices)

    def test_dependabot_can_wait_for_its_disposition_until_queueing(self) -> None:
        repo = {"full_name": "gobifrost/bifrost"}
        pr = {
            "number": 11, "state": "open", "draft": False,
            "user": {"login": "dependabot[bot]", "type": "Bot"},
            "head": {"ref": "dependabot/pip/group", "repo": repo},
            "base": {"ref": "main", "repo": repo},
        }
        errors, notices = product_updates.validate_event(
            {"pull_request": pr}, self.disposition_data(),
        )
        self.assertEqual([], errors)
        self.assertIn("pr-11.json before queueing", notices[0])
        for event in (
            {"merge_group": {"pull_requests": [pr]}},
            {"pull_request": {**pr, "head": {**pr["head"], "repo": {"full_name": "other/fork"}}}},
            {"pull_request": {**pr, "user": {"login": "maintainer", "type": "User"}}},
        ):
            errors, notices = product_updates.validate_event(event, self.disposition_data())
            self.assertEqual(1, len(errors))
            self.assertIn("missing canonical disposition for pr:11", errors[0])
            self.assertEqual([], notices)

    def test_draft_disposition_and_highlight_require_approval_before_ready(self) -> None:
        entry = self.entry_data()
        entry["contributors"] = [
            {"login": "octocat", "profile_url": "https://github.com/octocat", "source_pr": 10}
        ]
        pr = {"number": 10, "user": {"login": "octocat"}, "state": "open", "merged": False}
        for label in ("pr:10", f"entry {ENTRY_ID}"):
            with self.subTest(label=label):
                dispositions = self.disposition_data()
                entry["review"]["status"] = "draft" if label.startswith("entry") else "approved"
                if label == "pr:10":
                    dispositions["items"][label]["review"]["status"] = "draft"
                errors, notices = product_updates.validate_event(
                    {"action": "synchronize", "pull_request": {**pr, "draft": True}},
                    dispositions, [entry],
                )
                self.assertEqual([], errors)
                self.assertEqual([f"{label}: finish the draft review before marking ready."], notices)
                for event in (
                    {"action": "ready_for_review", "pull_request": {**pr, "draft": False}},
                    {"merge_group": {"pull_requests": [pr]}},
                ):
                    errors, notices = product_updates.validate_event(event, dispositions, [entry])
                    self.assertEqual([f"{label}: draft review is not eligible"], errors)
                    self.assertEqual([], notices)

    def test_typescript_resolves_bundle_schema_references(self) -> None:
        generated = product_updates.typescript(
            Path(__file__).parent.parent / "product-updates" / "schema.json"
        )
        self.assertIn("contributors: BundleContributor[]", generated)
        self.assertNotIn("contributors: bundleContributor[]", generated)
        self.assertIn("target_ref: string", generated)
        self.assertIn("pinned?: boolean", generated)

    def test_bundle_schema_drives_types_and_rejects_missing_output_fields(self) -> None:
        path = self.content / "schema.json"
        schema = json.loads(path.read_text())
        schema["$defs"]["bundleEntry"]["properties"]["reviewerNote"] = {
            "type": "string"
        }
        schema["$defs"]["bundleEntry"]["required"].append("reviewerNote")
        self._write_json(path, schema)
        self.assertIn("reviewerNote: string", product_updates.typescript(path))
        with self.assertRaisesRegex(ValueError, "reviewerNote"):
            product_updates.build_bundle(
                self.content,
                self.inventory,
                self.dispositions,
                TARGET,
                "/product-updates/",
            )

    def test_event_rejects_unknown_source_pr(self) -> None:
        entry = self.entry_data()
        entry["sources"].append({"pr": 999})
        entry["contributors"] = [
            {
                "login": "octocat",
                "profile_url": "https://github.com/octocat",
                "source_pr": 10,
            }
        ]
        errors, _ = product_updates.validate_event(
            {"pull_request": {"number": 10, "user": {"login": "octocat"}}},
            self.disposition_data(),
            [entry],
            self.inventory_data(),
        )
        self.assertTrue(any("#999 is not verified" in error for error in errors))

    def test_schema_rejects_unknown_fields_and_invalid_timestamps(self) -> None:
        data = self.entry_data()
        data["published_at"] = "tomorrowZ"
        data["invented"] = True
        (self.content / "entries" / f"{ENTRY_ID}.md").unlink()
        self.write_entry(data)

        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )

        self.assertTrue(any("published_at" in error for error in errors))
        self.assertTrue(
            any("invented" in error and "not allowed" in error for error in errors)
        )

    def test_direct_commit_source_and_draft_historical_dispositions(self) -> None:
        direct = "d" * 40
        inventory = self.inventory_data()
        inventory["commits"].append({"sha": direct, "subject": "Direct fix", "prs": []})
        self._write_json(self.inventory, inventory)
        dispositions = self.disposition_data()
        dispositions["items"]["pr:10"]["review"]["status"] = "draft"
        dispositions["items"][f"commit:{direct}"] = {
            "classification": "other",
            "entry_ids": [],
            "review": {"status": "draft", "evidence": ["audit"]},
        }
        self.write_dispositions(dispositions)

        errors = product_updates.validate_content(
            self.content, self.inventory, self.dispositions, TARGET
        )

        self.assertEqual([], errors)

    def test_reviewed_direct_commit_is_preserved_in_other_changes(self) -> None:
        inventory = self.inventory_data()
        inventory["commits"][0]["prs"] = []
        inventory["prs"] = []
        self._write_json(self.inventory, inventory)
        disposition = self.disposition_data()
        disposition["items"] = {
            f"commit:{COMMIT}": {
                "classification": "other",
                "entry_ids": [],
                "summary": "A direct repair",
                "review": {"status": "approved", "evidence": ["review"]},
            }
        }
        self.write_dispositions(disposition)
        (self.content / "entries" / f"{ENTRY_ID}.md").unlink()
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertEqual("A direct repair", bundle["other_changes"][0]["title"])
        self.assertTrue(bundle["other_changes"][0]["url"].endswith(COMMIT))

    def test_release_resolves_inline_asset_links_and_keeps_credit_association(
        self,
    ) -> None:
        self.write_entry(body=f"See [the screenshot](assets/{ENTRY_ID}/screen.png).")
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )

        body = product_updates.render_release(
            bundle, f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/"
        )

        self.assertNotIn(f"](assets/{ENTRY_ID}/screen.png)", body)
        self.assertIn(
            f"](https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/product-updates/assets/{ENTRY_ID}/screen.png)",
            body,
        )
        self.assertEqual(1, body.count("screen.png"))
        self.assertIn("[octocat](https://github.com/octocat) (#10)", body)

    def test_asset_map_is_stable_and_only_imports_validated_assets(self) -> None:
        output = product_updates.asset_map(self.content)

        self.assertIn(f'"assets/{ENTRY_ID}/screen.png"', output)
        self.assertIn("?url", output)
        self.assertNotIn("../", output)

    def test_other_change_uses_reviewed_disposition_summary(self) -> None:
        dispositions = self.disposition_data()
        dispositions["items"]["pr:10"] = {
            "classification": "other",
            "entry_ids": [],
            "summary": "A reader-friendly summary",
            "category": "hardening",
            "review": {"status": "approved", "evidence": ["review"]},
        }
        self.write_dispositions(dispositions)
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )

        self.assertEqual(
            "A reader-friendly summary", bundle["other_changes"][0]["title"]
        )
        self.assertEqual("hardening", bundle["other_changes"][0]["category"])

    def test_release_assets_are_pinned_to_content_ref_not_eligibility_target(
        self,
    ) -> None:
        content_ref = "e" * 40
        bundle = product_updates.build_bundle(
            self.content,
            self.inventory,
            self.dispositions,
            TARGET,
            "/product-updates/",
            content_ref=content_ref,
        )

        body = product_updates.render_release(
            bundle,
            f"https://raw.githubusercontent.com/gobifrost/bifrost/{content_ref}/",
        )

        self.assertEqual(content_ref, bundle["content_ref"])
        self.assertIn(f"/{content_ref}/product-updates/assets/", body)

    def test_explicit_preview_includes_staged_entry_without_landed_sources(
        self,
    ) -> None:
        data = self.entry_data()
        data["sources"] = []
        data["eligibility"] = {
            "requires_prs": [],
            "requires_commits": [],
            "staged": True,
        }
        data["review"] = {"status": "draft", "evidence": ["preview"]}
        (self.content / "entries" / f"{ENTRY_ID}.md").unlink()
        self.write_entry(data)

        bundle = product_updates.build_bundle(
            self.content,
            self.inventory,
            self.dispositions,
            TARGET,
            "/product-updates/",
            allow_draft=True,
            include_staged=True,
        )

        self.assertEqual([ENTRY_ID], [entry["id"] for entry in bundle["entries"]])

    PROMPT = (
        "You are helping me with this Bifrost change: one worker service.\n"
        "1. Inspect my setup and report what applies.\n"
        "2. Propose the exact changes, and wait for my confirmation.\n"
        "See https://docs.gobifrost.com/install and "
        "https://github.com/gobifrost/bifrost/pull/10."
    )

    def test_agent_prompt_is_bundled_and_rendered_collapsed_in_a_text_fence(
        self,
    ) -> None:
        data = self.entry_data()
        data["agent_prompt"] = self.PROMPT
        self.write_entry(data, "Approved. [Open Settings](/settings)")
        bundle = product_updates.build_bundle(
            self.content, self.inventory, self.dispositions, TARGET, "/product-updates/"
        )
        self.assertEqual(self.PROMPT, bundle["entries"][0]["agent_prompt"])

        rendered = product_updates.render_release(
            bundle, f"https://raw.githubusercontent.com/gobifrost/bifrost/{TARGET}/"
        )

        self.assertIn(
            "#### Agent Prompt\n\n"
            "Copy this prompt to have your coding agent help you with this change.\n\n"
            "<details>\n<summary>Show Prompt</summary>\n\n```text\n"
            + self.PROMPT
            + "\n```\n\n</details>\n\nSources:",
            rendered,
        )

    def test_agent_prompt_words_do_not_count_toward_the_entry_budget(self) -> None:
        data = self.entry_data()
        data["agent_prompt"] = self.PROMPT + " step" * 300
        self.write_entry(data, "word " * 60)
        self.assertEqual(
            [],
            product_updates.validate_content(
                self.content, self.inventory, self.dispositions, TARGET
            ),
        )

    def test_agent_prompt_rules(self) -> None:
        cases = {
            "exceeds 400 words": "wait for my confirmation " + "x " * 400,
            "must not contain raw HTML": (
                "Run <script>x</script>, then wait for my confirmation."
            ),
            "must not contain backticks": (
                "Run `docker compose up`, then wait for my confirmation."
            ),
            "links only to the Bifrost docs": (
                "Read https://example.com/x, then wait for my confirmation."
            ),
            "must tell the agent to 'wait for my confirmation'": (
                "Apply the changes right away."
            ),
        }
        for message, prompt in cases.items():
            with self.subTest(message):
                data = self.entry_data()
                data["agent_prompt"] = prompt
                self.write_entry(data)
                errors = product_updates.validate_content(
                    self.content, self.inventory, self.dispositions, TARGET
                )
                self.assertTrue(
                    any(message in error for error in errors), (message, errors)
                )

    def test_agent_prompt_schema_requires_non_empty_text(self) -> None:
        for agent_prompt in ("", {"prompt": "wait for my confirmation"}):
            with self.subTest(agent_prompt):
                data = self.entry_data()
                data["agent_prompt"] = agent_prompt
                self.write_entry(data)
                self.assertNotEqual(
                    [],
                    product_updates.validate_content(
                        self.content, self.inventory, self.dispositions, TARGET
                    ),
                )


if __name__ == "__main__":
    unittest.main()
