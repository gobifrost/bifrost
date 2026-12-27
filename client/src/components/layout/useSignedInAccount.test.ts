import { renderHook } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

const auth = vi.hoisted(() => ({
	user: null as { email: string; name?: string } | null,
}));
const profile = vi.hoisted(() => ({
	data: undefined as
		| { email: string; name: string | null; has_avatar: boolean }
		| undefined,
	dataUpdatedAt: 0,
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/hooks/useProfile", () => ({ useProfile: () => profile }));
vi.mock("@/services/profile", () => ({
	profileService: { getAvatarUrl: () => "/api/profile/avatar" },
}));

import { useSignedInAccount } from "./useSignedInAccount";

beforeEach(() => {
	auth.user = { email: "session@example.com", name: "Session User" };
	profile.data = undefined;
	profile.dataUpdatedAt = 0;
});

it("prefers the loaded profile and stamps its avatar URL", () => {
	profile.data = {
		email: "ada@example.com",
		name: "Ada King Lovelace",
		has_avatar: true,
	};
	profile.dataUpdatedAt = 42;
	expect(renderHook(() => useSignedInAccount()).result.current).toEqual({
		name: "Ada King Lovelace",
		email: "ada@example.com",
		initials: "AK",
		avatarUrl: "/api/profile/avatar?t=42",
	});
});

it("uses the email when the profile has no name", () => {
	profile.data = {
		email: "ada@example.com",
		name: null,
		has_avatar: false,
	};
	expect(renderHook(() => useSignedInAccount()).result.current).toEqual({
		name: "ada",
		email: "ada@example.com",
		initials: "A",
		avatarUrl: null,
	});
});

it("shows the session user until the profile loads", () => {
	expect(renderHook(() => useSignedInAccount()).result.current).toEqual({
		name: "Session User",
		email: "session@example.com",
		initials: "S",
		avatarUrl: null,
	});
});
