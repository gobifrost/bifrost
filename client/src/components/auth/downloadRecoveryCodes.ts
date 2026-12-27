/** Save MFA recovery codes as a text file with instructions for keeping them. */
export function downloadRecoveryCodes(codes: string[]) {
	const text = `Bifrost Recovery Codes
Generated: ${new Date().toISOString()}

These codes can be used to access your account if you lose your authenticator device.
Each code can only be used once.

${codes.join("\n")}

Keep these codes in a secure location.
`;
	const blob = new Blob([text], { type: "text/plain" });
	const url = URL.createObjectURL(blob);
	const a = document.createElement("a");
	a.href = url;
	a.download = "bifrost-recovery-codes.txt";
	a.click();
	URL.revokeObjectURL(url);
}
