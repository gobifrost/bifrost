import { createContext, useContext } from "react";
import {
	Node,
	NodeViewWrapper,
	ReactNodeViewRenderer,
	type NodeViewProps,
} from "@tiptap/react";

export const KnowledgeImageSources = createContext<Record<string, string>>({});

function KnowledgeImageView({ node }: NodeViewProps) {
	const urls = useContext(KnowledgeImageSources);
	const name = String(node.attrs.name);
	const url = Object.hasOwn(urls, name) ? urls[name] : undefined;
	const alt = String(node.attrs.alt);
	return (
		<NodeViewWrapper className="max-w-full">
			{url ? (
				<img
					src={url}
					alt={alt}
					referrerPolicy="no-referrer"
					className="max-w-full rounded"
				/>
			) : (
				<span>{alt || name}</span>
			)}
		</NodeViewWrapper>
	);
}

export const KnowledgeImageNode = Node.create({
	name: "knowledgeImage",
	group: "block",
	atom: true,
	selectable: true,
	addAttributes() {
		return { name: { default: "" }, alt: { default: "" } };
	},
	markdownTokenName: "image",
	parseMarkdown(token, helpers) {
		const match = /^attachment:([A-Za-z0-9_-]{1,80})$/.exec(
			token.href ?? "",
		);
		if (!match || token.title) return [];
		return helpers.createNode("knowledgeImage", {
			name: match[1],
			alt: token.text ?? "",
		});
	},
	renderMarkdown(node) {
		const { name, alt } = node.attrs ?? {};
		return `![${alt ?? ""}](attachment:${name ?? ""})`;
	},
	renderHTML({ node }) {
		return ["div", {}, node.attrs.alt || node.attrs.name];
	},
	addNodeView() {
		return ReactNodeViewRenderer(KnowledgeImageView);
	},
});
