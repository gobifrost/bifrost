import { useCallback, useEffect, useRef, useState } from "react";

const minimumWidth = 256;
const maximumWidth = 480;
const defaultWidth = 320;
const preferenceKey = "bifrost.chat-sidebar-width.desktop";

function clampWidth(width: number) {
	return Math.min(maximumWidth, Math.max(minimumWidth, width));
}

function loadPreference() {
	if (typeof window === "undefined") return defaultWidth;
	try {
		const value = window.localStorage.getItem(preferenceKey);
		if (value === null) return defaultWidth;
		const saved = Number(value);
		return Number.isFinite(saved) ? clampWidth(saved) : defaultWidth;
	} catch {
		return defaultWidth;
	}
}

export function useChatSidebarWidth() {
	const [width, setWidth] = useState(loadPreference);

	const updateWidth = useCallback((nextWidth: number) => {
		const clamped = clampWidth(nextWidth);
		setWidth(clamped);
		try {
			window.localStorage.setItem(preferenceKey, String(clamped));
		} catch {
			// The current window can still resize when browser storage is disabled.
		}
	}, []);

	return { width, updateWidth };
}

export function ChatSidebarResizeHandle({
	width,
	onWidthChange,
}: {
	width: number;
	onWidthChange: (width: number) => void;
}) {
	const dragOffset = useRef(0);
	const [dragging, setDragging] = useState(false);

	useEffect(() => {
		if (!dragging) return;
		const stop = () => setDragging(false);
		window.addEventListener("pointerup", stop);
		window.addEventListener("pointercancel", stop);
		return () => {
			window.removeEventListener("pointerup", stop);
			window.removeEventListener("pointercancel", stop);
		};
	}, [dragging]);

	return (
		<div
			role="separator"
			aria-label="Resize chat sidebar"
			aria-orientation="vertical"
			aria-valuemin={minimumWidth}
			aria-valuemax={maximumWidth}
			aria-valuenow={width}
			aria-valuetext={`${width} pixels wide`}
			tabIndex={0}
			className="absolute inset-y-0 -right-1 z-20 block w-2 cursor-col-resize touch-none outline-none focus-visible:bg-ring/30"
			onPointerDown={(event) => {
				if (event.button !== 0 || event.pointerType === "touch") return;
				dragOffset.current = event.clientX - width;
				event.currentTarget.setPointerCapture(event.pointerId);
				setDragging(true);
			}}
			onPointerMove={(event) => {
				if (!dragging) return;
				onWidthChange(event.clientX - dragOffset.current);
			}}
			onKeyDown={(event) => {
				const step = event.shiftKey ? 32 : 16;
				const change = (nextWidth: number) => {
					event.preventDefault();
					onWidthChange(nextWidth);
				};
				if (event.key === "ArrowLeft") change(width - step);
				if (event.key === "ArrowRight") change(width + step);
				if (event.key === "Home") change(minimumWidth);
				if (event.key === "End") change(maximumWidth);
			}}
		/>
	);
}
