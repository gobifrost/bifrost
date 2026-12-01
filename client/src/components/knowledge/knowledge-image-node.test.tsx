import { MarkdownManager } from "@tiptap/markdown";
import StarterKit from "@tiptap/starter-kit";
import { describe, expect, it } from "vitest";
import { KnowledgeImageNode } from "./knowledge-image-node";
import { canEditMarkdownVisually } from "../ui/tiptap-markdown";

describe("knowledge image Markdown", () => {
	it("round-trips the document-local reference without a download URL", () => {
		const manager = new MarkdownManager({
			extensions: [StarterKit, KnowledgeImageNode],
		});
		const markdown =
			"Install the policy.\n\n![Policy settings](attachment:settings)";
		const document = manager.parse(markdown);
		const serialized = manager.serialize(document);

		expect(document.content?.[1]).toMatchObject({
			type: "knowledgeImage",
			attrs: { name: "settings", alt: "Policy settings" },
		});
		expect(canEditMarkdownVisually(manager, markdown, serialized)).toBe(
			true,
		);
	});
});
