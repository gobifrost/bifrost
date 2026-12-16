import { useId, useState } from "react";
import { Check, ChevronDown, Layers, MoreHorizontal, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
	Dialog,
	DialogContent,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	ContextMenu,
	ContextMenuContent,
	ContextMenuItem,
	ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import { useChatSpaces, useChatSpaceSelection } from "./useChatSpaces";

import { ChatSpaceMark } from "./ChatSpaceMark";
import type {
	ChatSpace,
	ChatSpaceCreate,
	ChatSpaceUpdate,
} from "./useChatSpaces";

type Editor =
	| { mode: "create" }
	| {
			mode: "rename";
			spaceId: string;
			name: string;
			appearance: ChatSpace["appearance"];
	  };

const appearanceOptions: ReadonlyArray<{
	value: ChatSpace["appearance"];
	label: string;
}> = [
	{ value: "folder", label: "Folder" },
	{ value: "development", label: "Development" },
	{ value: "service", label: "Service" },
];

export function ChatSpacesNav({ onNewChat }: { onNewChat: () => void }) {
	const {
		spaces,
		createSpace,
		renameSpace,
		deleteSpace,
		isLoading,
		isSaving,
		isDeleting,
	} = useChatSpaces();
	const { selectedSpaceId, selectSpace } = useChatSpaceSelection();
	const [editor, setEditor] = useState<Editor | null>(null);
	const [expanded, setExpanded] = useState(true);
	const spacesId = useId();
	const [deleteTarget, setDeleteTarget] = useState<{
		id: string;
		name: string;
	} | null>(null);
	const [deleteError, setDeleteError] = useState<string | null>(null);

	async function removeSpace() {
		if (!deleteTarget) return;
		setDeleteError(null);
		try {
			await deleteSpace(deleteTarget.id);
			if (selectedSpaceId === deleteTarget.id) selectSpace(null);
			setDeleteTarget(null);
		} catch {
			setDeleteError("Could not delete this space.");
		}
	}

	return (
		<nav aria-label="Chat spaces" className="pt-1">
			<div className="flex items-center justify-between gap-2">
				<h2 className="min-w-0">
					<button
						type="button"
						aria-expanded={expanded}
						aria-controls={spacesId}
						onClick={() => setExpanded((current) => !current)}
						className="flex min-h-8 items-center gap-1.5 rounded px-2 text-xs font-semibold text-muted-foreground pointer-coarse:min-h-11 hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/25"
					>
						<ChevronDown
							className={cn(
								"size-4 transition-transform motion-reduce:transition-none",
								!expanded && "-rotate-90",
							)}
							aria-hidden="true"
						/>
						Spaces
					</button>
				</h2>
				<Button
					variant="ghost"
					size="icon-sm"
					className="size-7 [@media(pointer:coarse)]:size-11"
					aria-label="Create Space"
					onClick={() => setEditor({ mode: "create" })}
				>
					<Plus className="size-4" aria-hidden="true" />
				</Button>
			</div>
			<div
				id={spacesId}
				hidden={!expanded}
				className="grid min-w-0 grid-cols-1"
			>
				<SpaceButton
					name="All Chats"
					selected={!selectedSpaceId}
					onClick={() => selectSpace(null)}
				/>
				{spaces.map((space) => {
					function actions(
						Item: typeof DropdownMenuItem | typeof ContextMenuItem,
					) {
						return (
							<>
								<Item
									onSelect={() => {
										selectSpace(space.id);
										onNewChat();
									}}
								>
									New Chat in Space
								</Item>
								<Item
									onSelect={() =>
										setEditor({
											mode: "rename",
											spaceId: space.id,
											name: space.name,
											appearance: space.appearance,
										})
									}
								>
									Edit Space
								</Item>
								<Item
									variant="destructive"
									onSelect={() => setDeleteTarget(space)}
								>
									Delete Space
								</Item>
							</>
						);
					}

					return (
						<ContextMenu key={space.id}>
							<ContextMenuTrigger asChild>
								<div
									className="group flex min-w-0 items-center"
									onKeyDown={(event) => {
										if (
											event.key !== "ContextMenu" &&
											!(
												event.shiftKey &&
												event.key === "F10"
											)
										) {
											return;
										}
										event.preventDefault();
										const rect =
											event.currentTarget.getBoundingClientRect();
										event.currentTarget.dispatchEvent(
											new MouseEvent("contextmenu", {
												bubbles: true,
												clientX: rect.left,
												clientY: rect.bottom,
											}),
										);
									}}
								>
									<SpaceButton
										name={space.name}
										appearance={space.appearance}
										selected={selectedSpaceId === space.id}
										onClick={() =>
											selectSpace(
												selectedSpaceId === space.id
													? null
													: space.id,
											)
										}
									/>
									<DropdownMenu>
										<DropdownMenuTrigger asChild>
											<Button
												variant="ghost"
												size="icon-sm"
												className="size-8 shrink-0 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:size-11 [@media(hover:none)]:opacity-100"
												aria-label={`Actions for ${space.name}`}
											>
												<MoreHorizontal
													className="size-4"
													aria-hidden="true"
												/>
											</Button>
										</DropdownMenuTrigger>
										<DropdownMenuContent align="end">
											{actions(DropdownMenuItem)}
										</DropdownMenuContent>
									</DropdownMenu>
								</div>
							</ContextMenuTrigger>
							<ContextMenuContent>
								{actions(ContextMenuItem)}
							</ContextMenuContent>
						</ContextMenu>
					);
				})}
			</div>
			{isLoading && (
				<p className="px-2 py-1 text-xs text-muted-foreground">
					Loading spaces…
				</p>
			)}
			{editor && (
				<SpaceEditor
					editor={editor}
					pending={isSaving}
					onClose={() => setEditor(null)}
					onCreate={async (data) => {
						const space = await createSpace(data);
						selectSpace(space.id);
					}}
					onRename={async (data) => {
						if (editor.mode === "rename") {
							await renameSpace(editor.spaceId, data);
						}
					}}
				/>
			)}
			<AlertDialog
				open={Boolean(deleteTarget)}
				onOpenChange={(open) => {
					if (!open && !isDeleting) setDeleteTarget(null);
				}}
			>
				<AlertDialogContent>
					<AlertDialogHeader>
						<AlertDialogTitle>Delete Space?</AlertDialogTitle>
						<AlertDialogDescription>
							Your chats in {deleteTarget?.name} will move to All
							Chats.
						</AlertDialogDescription>
					</AlertDialogHeader>
					{deleteError && (
						<p role="alert" className="text-sm text-destructive">
							{deleteError}
						</p>
					)}
					<AlertDialogFooter>
						<AlertDialogCancel disabled={isDeleting}>
							Cancel
						</AlertDialogCancel>
						<AlertDialogAction
							disabled={isDeleting}
							className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
							onClick={(event) => {
								event.preventDefault();
								void removeSpace();
							}}
						>
							{isDeleting ? "Deleting…" : "Delete Space"}
						</AlertDialogAction>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</nav>
	);
}

function SpaceButton({
	name,
	appearance,
	selected,
	onClick,
}: {
	name: string;
	appearance?: ChatSpace["appearance"];
	selected: boolean;
	onClick: () => void;
}) {
	return (
		<button
			type="button"
			aria-pressed={selected}
			onClick={onClick}
			className={cn(
				"flex min-h-8 w-full min-w-0 flex-1 items-center gap-2 px-2 text-left text-sm hover:bg-muted/60 focus-visible:outline-2 focus-visible:outline-ring [@media(pointer:coarse)]:min-h-11",
				selected && "bg-muted/60 text-muted-foreground",
			)}
		>
			{appearance ? (
				<ChatSpaceMark appearance={appearance} />
			) : (
				<Layers
					className="size-4 shrink-0 text-muted-foreground"
					aria-hidden="true"
				/>
			)}
			<span className="min-w-0 flex-1 truncate">{name}</span>
			{selected && (
				<Check className="size-4 shrink-0" aria-hidden="true" />
			)}
		</button>
	);
}

function SpaceEditor({
	editor,
	pending,
	onClose,
	onCreate,
	onRename,
}: {
	editor: Editor;
	pending: boolean;
	onClose: () => void;
	onCreate: (data: ChatSpaceCreate) => Promise<void>;
	onRename: (data: ChatSpaceUpdate) => Promise<void>;
}) {
	const [name, setName] = useState(
		editor.mode === "rename" ? editor.name : "",
	);
	const [appearance, setAppearance] = useState<ChatSpace["appearance"]>(
		editor.mode === "rename" ? editor.appearance : "folder",
	);
	const [error, setError] = useState<string | null>(null);
	const creating = editor.mode === "create";
	const title = creating ? "Create Space" : "Edit Space";

	async function save(event: React.FormEvent<HTMLFormElement>) {
		event.preventDefault();
		const trimmed = name.trim();
		if (!trimmed) {
			setError("Enter a space name.");
			return;
		}
		setError(null);
		try {
			if (creating) await onCreate({ name: trimmed, appearance });
			else {
				const update: ChatSpaceUpdate = {};
				if (trimmed !== editor.name) update.name = trimmed;
				if (appearance !== editor.appearance)
					update.appearance = appearance;
				if (Object.keys(update).length === 0) {
					onClose();
					return;
				}
				await onRename(update);
			}
			onClose();
		} catch {
			setError(`Could not ${creating ? "create" : "edit"} this space.`);
		}
	}

	return (
		<Dialog open onOpenChange={(open) => !open && !pending && onClose()}>
			<DialogContent>
				<DialogHeader>
					<DialogTitle>{title}</DialogTitle>
				</DialogHeader>
				<form
					className="space-y-4"
					onSubmit={(event) => void save(event)}
				>
					<div className="space-y-2">
						<Label htmlFor="chat-space-name">Name</Label>
						<Input
							id="chat-space-name"
							value={name}
							onChange={(event) => setName(event.target.value)}
							autoFocus
						/>
					</div>
					<fieldset className="space-y-2">
						<legend className="text-sm font-medium">
							Appearance
						</legend>
						<div className="grid grid-cols-3 gap-2">
							{appearanceOptions.map((option) => (
								<Button
									key={option.value}
									type="button"
									variant={
										appearance === option.value
											? "secondary"
											: "outline"
									}
									aria-pressed={appearance === option.value}
									className="min-h-11 gap-1.5 px-2"
									onClick={() => setAppearance(option.value)}
								>
									<ChatSpaceMark appearance={option.value} />
									{option.label}
								</Button>
							))}
						</div>
					</fieldset>
					{error && (
						<p role="alert" className="text-sm text-destructive">
							{error}
						</p>
					)}
					<DialogFooter>
						<Button
							type="button"
							variant="outline"
							disabled={pending}
							onClick={onClose}
						>
							Cancel
						</Button>
						<Button type="submit" disabled={pending}>
							{pending ? "Saving…" : creating ? "Create" : "Save"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}
