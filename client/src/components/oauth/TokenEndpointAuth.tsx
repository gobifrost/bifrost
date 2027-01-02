import { useId } from "react";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { components } from "@/lib/v1";

export type TokenMethod = Exclude<NonNullable<
	components["schemas"]["CreateOAuthConnectionRequest"]["token_endpoint_auth_method"]
>, "private_key_jwt">;

export function TokenEndpointAuth({
	method,
	onChange,
	disabled,
	allowPublic = true,
}: {
	method: TokenMethod;
	onChange: (value: TokenMethod) => void;
	disabled?: boolean;
	allowPublic?: boolean;
}) {
	const id = useId();
	return (
		<div className="space-y-2">
			<Label htmlFor={id}>Token Endpoint Authentication</Label>
			<Select value={method} disabled={disabled} onValueChange={(value) => onChange(value as TokenMethod)}>
				<SelectTrigger id={id} className="w-full"><SelectValue /></SelectTrigger>
				<SelectContent>
					{allowPublic && <SelectItem value="none">Public Client (PKCE)</SelectItem>}
					<SelectItem value="client_secret_post">Client Secret in Request Body</SelectItem>
					<SelectItem value="client_secret_basic">HTTP Basic</SelectItem>
				</SelectContent>
			</Select>
		</div>
	);
}
