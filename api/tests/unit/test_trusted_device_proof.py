import hashlib

from src.services.mfa_service import MFAService


def test_trusted_device_proof_rejects_legacy_and_malformed_values():
    proof = "A" * 43
    fingerprint = MFAService.trusted_device_fingerprint(proof)
    assert fingerprint is not None
    assert fingerprint != hashlib.sha256(f"{proof}:".encode()).hexdigest()
    assert MFAService.trusted_device_fingerprint(None) is None
    assert MFAService.trusted_device_fingerprint("invalid") is None
    assert MFAService.trusted_device_fingerprint("!" * 43) is None
    assert MFAService.trusted_device_fingerprint("B" * 43) != fingerprint
