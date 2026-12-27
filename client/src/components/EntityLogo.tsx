import { useState, type ReactNode } from "react";

import { useEntityLogoVersion } from "./entityLogoVersions";

export type EntityLogoProps = {
	entityType: "app" | "agent" | "solution" | "integration" | "form";
	entityId: string;
	fallback: ReactNode;
	size: number;
	cacheKey?: string;
	className?: string;
	imageClassName?: string;
	"aria-label"?: string;
	"aria-hidden"?: boolean;
	/**
	 * Logo source from the list/detail response. A string is rendered directly,
	 * null means there is no logo, and undefined retains the endpoint behavior
	 * used by upload surfaces.
	 */
	logo?: string | null;
};

const PATHS: Record<EntityLogoProps["entityType"], string> = {
	app: "/api/applications",
	agent: "/api/agents",
	solution: "/api/solutions",
	integration: "/api/integrations",
	form: "/api/forms",
};

export function EntityLogo({
	entityType,
	entityId,
	cacheKey,
	logo,
	...presentation
}: EntityLogoProps) {
	const globalVersion = useEntityLogoVersion(entityType, entityId);
	const base = `${PATHS[entityType]}/${entityId}/logo`;
	const effectiveKey = cacheKey ?? globalVersion?.toString() ?? null;
	const endpointSource = effectiveKey
		? `${base}?v=${encodeURIComponent(effectiveKey)}`
		: base;
	const src = logo === null ? null : (logo ?? endpointSource);
	return <LogoImage src={src} {...presentation} />;
}

type LogoImageProps = Omit<EntityLogoProps, "entityType" | "entityId" | "cacheKey" | "logo"> & {
	src: string | null;
};

/** Render a resolved logo without needing access to its owning entity. */
export function LogoImage({
	src,
	fallback,
	size,
	className,
	imageClassName,
	"aria-label": ariaLabel,
	"aria-hidden": ariaHidden,
}: LogoImageProps) {
	const [erroredSource, setErroredSource] = useState<string | null>(null);
	const [loadedSource, setLoadedSource] = useState<string | null>(null);
	const hasUsableSource = src !== null && erroredSource !== src;
	const imageLoaded = src !== null && loadedSource === src;

	return (
		<span
			className={`relative inline-grid place-items-center overflow-hidden rounded-[var(--bf-radius-control)] border border-border/70 bg-[var(--bf-surface-4)] ${className ?? ""}`}
			style={{ width: size, height: size }}
			aria-label={ariaLabel}
			aria-hidden={ariaHidden}
		>
			{(!hasUsableSource || !imageLoaded) && (
				<span className="absolute inset-0 grid place-items-center">
					{fallback}
				</span>
			)}
			{hasUsableSource ? (
				<img
					data-testid="entity-logo"
					src={src}
					alt=""
					width={size}
					height={size}
					className={`absolute inset-0 h-full w-full object-cover transition-opacity duration-150 motion-reduce:transition-none ${imageClassName ?? ""} ${imageLoaded ? "opacity-100" : "opacity-0"}`}
					onLoad={() => setLoadedSource(src)}
					onError={() => setErroredSource(src)}
				/>
			) : null}
		</span>
	);
}
