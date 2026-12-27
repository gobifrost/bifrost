import { useAuth } from "@/contexts/AuthContext";
import { useProfile } from "@/hooks/useProfile";
import { profileService } from "@/services/profile";

/** Name, email, initials and avatar the headers show for the signed-in user. */
export function useSignedInAccount() {
	const { user } = useAuth();
	const { data: profile, dataUpdatedAt } = useProfile();
	const email = profile?.email || user?.email || "Loading...";
	const name = profile
		? profile.name || profile.email.split("@")[0]
		: user?.name || user?.email?.split("@")[0] || "User";
	const initials = profile?.name
		? profile.name
				.split(" ")
				.map((part) => part[0])
				.join("")
				.toUpperCase()
				.slice(0, 2)
		: email[0].toUpperCase();
	// dataUpdatedAt busts the avatar cache without calling Date.now() in render.
	const avatarUrl =
		profile?.has_avatar && dataUpdatedAt
			? `${profileService.getAvatarUrl()}?t=${dataUpdatedAt}`
			: null;

	return { name, email, initials, avatarUrl };
}
