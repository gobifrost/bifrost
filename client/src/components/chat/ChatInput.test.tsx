/**
 * Component tests for ChatInput.
 *
 * Cover message send flow, disabled states, clear-after-send, @-trigger,
 * and the stop-vs-send button swap while loading.
 *
 * MentionPicker is exercised for the mention regression; useAgents is mocked
 * so the picker can render a stable local agent list.
 */

import { describe, it, expect, vi } from "vitest";
import { renderWithProviders, screen, fireEvent } from "@/test-utils";
import { act, waitFor } from "@testing-library/react";
import type { ChatModelProfileOption } from "@/services/chatModels";

const agentsRef: { data: Array<Record<string, unknown>> } = { data: [] };

vi.mock("@/hooks/useAgents", () => ({
	useAgents: () => ({ data: agentsRef.data }),
}));

import { ChatInput } from "./ChatInput";

agentsRef.data = [
	{
		id: "agent-1",
		name: "SupportBot",
		channels: ["chat"],
		description: "answers support tickets",
	},
	{
		id: "agent-2",
		name: "DevBot",
		channels: ["chat"],
		description: "writes code",
	},
	{
		id: "agent-3",
		name: "DataBot",
		channels: ["chat"],
		description: null,
	},
];

describe("ChatInput — send behavior", () => {
	it("Send button is disabled when the textarea is empty", () => {
		renderWithProviders(<ChatInput onSend={vi.fn()} />);
		// Enabled send button is the only non-Coming-soon non-disabled button.
		// The send button is the last rendered button (empty state).
		const sendButtons = screen
			.getAllByRole("button")
			.filter((b) => !b.hasAttribute("title"));
		expect(sendButtons[sendButtons.length - 1]).toBeDisabled();
	});

	it("calls onSend with the trimmed message and clears the textarea", async () => {
		const onSend = vi.fn();
		const { user } = renderWithProviders(<ChatInput onSend={onSend} />);

		const textarea = screen.getByPlaceholderText(
			/reply/i,
		) as HTMLTextAreaElement;
		fireEvent.change(textarea, { target: { value: "  hello world  " } });

		// Press Enter to submit.
		await user.type(textarea, "{Enter}");

		expect(onSend).toHaveBeenCalledWith("hello world", [], null);
		// Textarea is cleared post-send.
		expect(textarea.value).toBe("");
	});

	it("clears the submitted draft before transport acknowledgement", async () => {
		let resolveSend: (() => void) | undefined;
		const onSend = vi.fn(
			() =>
				new Promise<void>((resolve) => {
					resolveSend = resolve;
				}),
		);
		const { user } = renderWithProviders(<ChatInput onSend={onSend} />);
		const textarea = screen.getByPlaceholderText(
			/reply/i,
		) as HTMLTextAreaElement;
		fireEvent.change(textarea, { target: { value: "send immediately" } });

		await user.click(screen.getByRole("button", { name: /send message/i }));

		expect(textarea.value).toBe("");
		expect(onSend).toHaveBeenCalledOnce();
		await act(async () => resolveSend?.());
	});

	it("restores a submitted draft when submission fails", async () => {
		const onSend = vi.fn().mockRejectedValue(new Error("offline"));
		const { user } = renderWithProviders(<ChatInput onSend={onSend} />);
		const textarea = screen.getByPlaceholderText(
			/reply/i,
		) as HTMLTextAreaElement;
		fireEvent.change(textarea, { target: { value: "please retry" } });

		await user.click(screen.getByRole("button", { name: /send message/i }));

		await waitFor(() => expect(textarea.value).toBe("please retry"));
		expect(screen.getByRole("alert")).toHaveTextContent(
			"Message not sent: offline",
		);
		onSend.mockResolvedValueOnce(undefined);
		await user.click(screen.getByRole("button", { name: /send message/i }));
		await waitFor(() =>
			expect(screen.queryByRole("alert")).not.toBeInTheDocument(),
		);
		expect(onSend).toHaveBeenLastCalledWith("please retry", [], null);
	});

	it("Shift+Enter does not submit (line break instead)", async () => {
		const onSend = vi.fn();
		const { user } = renderWithProviders(<ChatInput onSend={onSend} />);

		const textarea = screen.getByPlaceholderText(/reply/i);
		fireEvent.change(textarea, { target: { value: "line one" } });
		await user.type(textarea, "{Shift>}{Enter}{/Shift}");

		expect(onSend).not.toHaveBeenCalled();
	});

	it("does not send when disabled", async () => {
		const onSend = vi.fn();
		const { user } = renderWithProviders(
			<ChatInput onSend={onSend} disabled />,
		);

		const textarea = screen.getByPlaceholderText(/reply/i);
		fireEvent.change(textarea, { target: { value: "hello" } });
		await user.type(textarea, "{Enter}");

		expect(onSend).not.toHaveBeenCalled();
	});
});

describe("ChatInput — @ mentions", () => {
	it("opens the mention picker when the user types @ at the start", async () => {
		const { user } = renderWithProviders(<ChatInput onSend={vi.fn()} />);
		const textarea = screen.getByPlaceholderText(/reply/i);
		await user.type(textarea, "@sup");
		expect(screen.getByPlaceholderText(/search agents/i)).toHaveValue(
			"sup",
		);
		expect(screen.getByText("SupportBot")).toBeInTheDocument();
	});

	it("adds a mention chip on agent select and removes the typed @search", async () => {
		const onSend = vi.fn();
		const { user, container } = renderWithProviders(
			<ChatInput onSend={onSend} />,
		);
		const textarea = screen.getByPlaceholderText(
			/reply/i,
		) as HTMLTextAreaElement;

		await user.type(textarea, "@sup");
		await user.click(screen.getByText("SupportBot"));

		// Chip appeared.
		expect(screen.getByText("SupportBot")).toBeInTheDocument();
		// The @Sup text is gone from the textarea.
		expect(textarea.value).toBe("");

		// Remove button for the chip is labelled via aria-label.
		const removeBtn = container.querySelector(
			'[aria-label="Remove SupportBot"]',
		) as HTMLButtonElement | null;
		expect(removeBtn).not.toBeNull();
	});

	it("sends the mention prefix when submitting with a chip but no text", async () => {
		const onSend = vi.fn();
		const { user } = renderWithProviders(<ChatInput onSend={onSend} />);
		const textarea = screen.getByPlaceholderText(
			/reply/i,
		) as HTMLTextAreaElement;

		await user.type(textarea, "@sup");
		await user.click(screen.getByText("SupportBot"));

		// Press Enter to send (placeholder changed to "Add a message...").
		await user.click(textarea);
		await user.keyboard("{Enter}");

		expect(onSend).toHaveBeenCalledWith("@[SupportBot]", [], null);
	});

	it("keeps focus in the composer and selects the highlighted mention on Tab", async () => {
		const { user } = renderWithProviders(<ChatInput onSend={vi.fn()} />);
		const textarea = screen.getByLabelText(
			/chat input/i,
		) as HTMLTextAreaElement;

		await user.click(textarea);
		await user.type(textarea, "@de");
		expect(screen.getByText("DevBot")).toBeInTheDocument();

		await user.keyboard("{Tab}");

		expect(screen.getByText("DevBot")).toBeInTheDocument();
		expect(textarea).toHaveFocus();
		expect(textarea.value).toBe("");
	});
});

describe("ChatInput — attachments and model profile", () => {
	it("submits specialist replies as text only", async () => {
		const onSend = vi.fn();
		const { user } = renderWithProviders(
			<ChatInput
				onSend={onSend}
				textOnly
				modelProfiles={[
					{
						id: "profile-balanced",
						name: "Balanced",
						label: "Balanced",
						capabilities: {
							image_input: false,
							pdf_input: false,
							tool_calling: false,
							source: "unknown",
							fingerprint: "",
						},
					},
				]}
				modelProfileId="profile-balanced"
			/>,
		);

		expect(
			screen.queryByRole("button", { name: "Attach files" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("combobox", { name: "Response model" }),
		).not.toBeInTheDocument();

		await user.type(screen.getByLabelText("Chat input"), "Need approval");
		await user.click(screen.getByRole("button", { name: "Send message" }));

		expect(onSend).toHaveBeenCalledWith("Need approval", [], null);
	});

	it("discards staged files and releases previews when switching to a text-only reply", async () => {
		const createPreview = vi.fn(() => "blob:draft-photo");
		const revokePreview = vi.fn();
		vi.stubGlobal("URL", class extends URL {
			static createObjectURL = createPreview;
			static revokeObjectURL = revokePreview;
		});
		try {
			const onSend = vi.fn();
			const profile: ChatModelProfileOption = {
				id: "images", name: "Images", label: "Images",
				capabilities: { image_input: true, pdf_input: false, tool_calling: false, source: "unknown", fingerprint: "" },
			};
			const composer = (textOnly: boolean) => (
				<ChatInput onSend={onSend} modelProfiles={[profile]} modelProfileId={profile.id} textOnly={textOnly} />
			);
			const { container, rerender, user } = renderWithProviders(composer(false));
			const photo = new File(["image"], "draft.png", { type: "image/png" });
			fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [photo] } });
			expect(createPreview).toHaveBeenCalledWith(photo);
			await user.type(screen.getByLabelText("Chat input"), "Keep this reply");

			rerender(composer(true));
			expect(revokePreview).toHaveBeenCalledWith("blob:draft-photo");
			expect(screen.getByLabelText("Chat input")).toHaveValue("Keep this reply");
			rerender(composer(false));
			expect(screen.queryByText("draft.png")).not.toBeInTheDocument();
			await user.click(screen.getByRole("button", { name: "Send message" }));
			expect(onSend).toHaveBeenCalledWith("Keep this reply", [], profile.id);
		} finally {
			vi.unstubAllGlobals();
		}
	});

	it("shows the latest matching model context in a compact popout", async () => {
		const { user } = renderWithProviders(
			<ChatInput
				onSend={vi.fn()}
				modelProfiles={[
					{
						id: "profile-balanced",
						name: "Balanced",
						label: "Balanced",
						capabilities: {
							image_input: false,
							pdf_input: false,
							tool_calling: false,
							source: "unknown",
							fingerprint: "",
						},
					},
				]}
				modelProfileId="profile-balanced"
				contextUsage={{
					input_tokens: 105_000,
					context_window: 475_000,
					cache_read_tokens: 78_750,
					model_profile_id: "profile-balanced",
				}}
			/>,
		);

		const contextTrigger = screen.getByRole("button", {
			name: "Context window",
		});
		await user.hover(contextTrigger);
		await user.click(contextTrigger);

		expect(screen.getByText("22% used (78% left)")).toBeInTheDocument();
		expect(
			screen.getByText(
				(_, element) =>
					element?.textContent === "105k / 475k tokens (75% cached)",
			),
		).toBeInTheDocument();
	});

	it("hides context from a previously selected response model", () => {
		const modelProfiles: ChatModelProfileOption[] = [
			{
				id: "profile-balanced",
				name: "Balanced",
				label: "Balanced",
				capabilities: {
					image_input: false,
					pdf_input: false,
					tool_calling: false,
					source: "unknown",
					fingerprint: "",
				},
			},
			{
				id: "profile-pro",
				name: "Pro",
				label: "Pro",
				capabilities: {
					image_input: false,
					pdf_input: false,
					tool_calling: false,
					source: "unknown",
					fingerprint: "",
				},
			},
		];
		const contextUsage = {
			input_tokens: 1_000,
			context_window: 10_000,
			cache_read_tokens: 0,
			model_profile_id: "profile-balanced",
		};
		const { rerender } = renderWithProviders(
			<ChatInput
				onSend={vi.fn()}
				modelProfiles={modelProfiles}
				modelProfileId="profile-balanced"
				contextUsage={contextUsage}
			/>,
		);

		expect(
			screen.getByRole("button", { name: "Context window" }),
		).toBeInTheDocument();

		rerender(
			<ChatInput
				onSend={vi.fn()}
				modelProfiles={modelProfiles}
				modelProfileId="profile-pro"
				contextUsage={contextUsage}
			/>,
		);

		expect(
			screen.queryByRole("button", { name: "Context window" }),
		).not.toBeInTheDocument();
	});

	it("matches the conversation column width", () => {
		const { container } = renderWithProviders(
			<ChatInput onSend={vi.fn()} />,
		);

		expect(container.firstElementChild?.firstElementChild).toHaveClass(
			"max-w-4xl",
		);
		expect(
			screen.getByLabelText("Chat input").closest(".bg-card"),
		).toHaveClass("bg-card", "text-card-foreground");
	});

	it("keeps primary composer controls touch-sized on phones", () => {
		const { container } = renderWithProviders(
			<ChatInput onSend={vi.fn()} />,
		);

		expect(
			screen.getByRole("button", { name: "Attach files" }),
		).toHaveClass("size-11");
		expect(
			screen.getByRole("button", { name: "Send message" }),
		).toHaveClass("size-11");
		expect(container.firstElementChild).toHaveClass(
			"pb-[max(0.75rem,env(safe-area-inset-bottom))]",
		);
	});

	it("sends a staged file without requiring message text", async () => {
		const onSend = vi.fn();
		const { user, container } = renderWithProviders(
			<ChatInput onSend={onSend} />,
		);
		const file = new File(["hello"], "notes.txt", { type: "text/plain" });
		const input = container.querySelector(
			'input[type="file"]',
		) as HTMLInputElement;
		fireEvent.change(input, { target: { files: [file] } });

		expect(screen.getByText("notes.txt")).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: /send message/i }));
		expect(onSend).toHaveBeenCalledWith("", [file], null);
	});

	it("sends the selected model profile id", async () => {
		const onSend = vi.fn();
		const { user } = renderWithProviders(
			<ChatInput
				onSend={onSend}
				modelProfiles={[
					{
						id: "profile-balanced",
						name: "Balanced",
						label: "Balanced",
						capabilities: {
							image_input: false,
							pdf_input: false,
							tool_calling: false,
							source: "unknown",
							fingerprint: "",
						},
					},
					{
						id: "profile-pro",
						name: "Research",
						label: "Research",
						capabilities: {
							image_input: false,
							pdf_input: false,
							tool_calling: true,
							source: "unknown",
							fingerprint: "",
						},
					},
				]}
				modelProfileId="profile-balanced"
			/>,
		);

		fireEvent.change(screen.getByPlaceholderText(/reply/i), {
			target: { value: "use the chosen profile" },
		});
		await user.click(screen.getByRole("button", { name: /send message/i }));

		expect(onSend).toHaveBeenCalledWith(
			"use the chosen profile",
			[],
			"profile-balanced",
		);
	});
});

describe("ChatInput — loading / stop button", () => {
	it("shows the Stop button while loading and fires onStop", async () => {
		const onStop = vi.fn();
		const { user } = renderWithProviders(
			<ChatInput onSend={vi.fn()} isLoading onStop={onStop} />,
		);

		const stopButton = screen.getByTitle(/stop generation/i);
		await user.click(stopButton);
		expect(onStop).toHaveBeenCalledTimes(1);
	});
});
