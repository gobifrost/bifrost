import { useEffect, useState, useMemo } from "react";
import { renderSVG } from "uqr";
import { Skeleton } from "@/components/ui/skeleton";
import { AlertCircle } from "lucide-react";

interface QRCodeProps {
	/** Data to encode in the QR code */
	data: string;
	/** Size in pixels (default: 200) */
	size?: number;
	/** CSS class for the container */
	className?: string;
	/** Alt text for accessibility */
	alt?: string;
}

/**
 * Inner component that handles a single QR code generation.
 * Remounted when data changes via key prop in parent.
 */
function QRCodeInner({
	data,
	size,
	className,
	alt,
}: Required<Omit<QRCodeProps, "className">> & { className: string }) {
	// Start with dataUrl null (loading state) - effect will populate it
	const [dataUrl, setDataUrl] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);

	useEffect(() => {
		let cancelled = false;

		queueMicrotask(() => {
			if (cancelled) return;

			try {
				const svg = renderSVG(data, {
					ecc: "M",
					border: 2,
					pixelSize: 1,
				});
				// Keep module edges sharp when the browser scales the SVG to the image size.
				const crispSvg = svg.replace(
					"<svg ",
					'<svg shape-rendering="crispEdges" ',
				);
				setDataUrl(
					`data:image/svg+xml,${encodeURIComponent(crispSvg)}`,
				);
			} catch (err) {
				console.error("QR code generation failed:", err);
				setError("Failed to generate QR code");
			}
		});

		return () => {
			cancelled = true;
		};
	}, [data, size]);

	// Loading: no dataUrl yet and no error
	if (!dataUrl && !error) {
		return (
			<Skeleton
				role="status"
				aria-label="Generating QR code"
				className={`rounded-[var(--bf-radius-control)] ${className}`}
				style={{ width: size, maxWidth: "100%", aspectRatio: "1" }}
			/>
		);
	}

	if (error) {
		return (
			<div
				role="alert"
				className={`flex min-w-0 flex-col items-center justify-center bg-muted rounded-[var(--bf-radius-control)] ${className}`}
				style={{ width: size, maxWidth: "100%", aspectRatio: "1" }}
			>
				<AlertCircle className="h-8 w-8 text-destructive mb-2" />
				<span className="text-sm text-muted-foreground text-center px-4">
					{error}
				</span>
			</div>
		);
	}

	return (
		<img
			src={dataUrl || ""}
			alt={alt}
			width={size}
			height={size}
			className={`h-auto max-w-full rounded-[var(--bf-radius-control)] ${className}`}
		/>
	);
}

export function QRCode({
	data,
	size = 200,
	className = "",
	alt = "QR Code",
}: QRCodeProps) {
	// Validate data - derive error state from props
	const dataError = useMemo(
		() => (!data ? "No data provided" : null),
		[data],
	);

	// If no data, show error state
	if (dataError) {
		return (
			<div
				role="alert"
				className={`flex min-w-0 flex-col items-center justify-center bg-muted rounded-[var(--bf-radius-control)] ${className}`}
				style={{ width: size, maxWidth: "100%", aspectRatio: "1" }}
			>
				<AlertCircle className="h-8 w-8 text-destructive mb-2" />
				<span className="text-sm text-muted-foreground text-center px-4">
					{dataError}
				</span>
			</div>
		);
	}

	// Render inner component with key to force remount on data change
	return (
		<QRCodeInner
			key={`${data}-${size}`}
			data={data}
			size={size}
			className={className}
			alt={alt}
		/>
	);
}

export default QRCode;
