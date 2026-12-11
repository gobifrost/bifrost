# Client addresses and trusted proxies

Rate limits, audit actors, and webhook source addresses use the ASGI client
address. Uvicorn replaces the socket peer using forwarded headers only when the
peer is in `FORWARDED_ALLOW_IPS`. The Bifrost container defaults to an empty
allowlist; Uvicorn itself defaults to `127.0.0.1` if the variable is unset.
Direct connections from untrusted peers ignore forwarded headers. Do not set this to `*` or to a network
containing untrusted clients or workloads.

**Migration prerequisite:** Before upgrading a proxied deployment, identify the
addresses the API actually sees and ensure each trusted proxy appends the socket
peer to `X-Forwarded-For` or replaces it with a verified client address. Uvicorn
walks the chain from right to left. Only trust addresses controlled by operators;
without the correct configuration, unrelated clients can share rate limits.

* **Compose:** The stock configuration gives nginx the reserved address
  `172.30.254.2` on an internal network shared only with the API, and trusts
  that address. Nginx reaches the API only through that network. A separate
  network carries traffic to the published listener.
  Restrict Docker network administration and the host to trusted operators.
  If the subnet overlaps an existing network, set
  `BIFROST_PROXY_SUBNET`, `BIFROST_PROXY_IP_RANGE`, and `BIFROST_PROXY_IP`
  in `.env` to a non-overlapping subnet, a dynamic allocation range within it,
  and a reserved proxy address outside that range, respectively. Recreating networks requires a maintenance
  window. If another proxy precedes nginx, configure `FORWARDED_ALLOW_IPS` to
  include the reserved nginx address and only the verified upstream proxy
  addresses. Ensure the upstream proxy sanitizes its forwarded headers.
* **Kubernetes:** `FORWARDED_ALLOW_IPS` in `bifrost-config` defaults to empty.
  Before rollout, configure dedicated, restricted proxy IPs or CIDRs observed by
  API pods, accounting for service NAT and rescheduling. The example ingress
  routes some paths directly to the API and others via client nginx; both paths
  must be covered. Do not trust a cluster pod CIDR shared with untrusted
  workloads. Enforce proxy identities with deployment network controls and ensure
  ingress sanitizes or appends the actual peer. If stable narrow identities are
  unavailable, establish them before rollout; otherwise all proxied clients may
  share a rate limit.
* **Standalone Uvicorn:** Leave the image's empty allowlist for direct access,
  or set `FORWARDED_ALLOW_IPS` to verified reverse-proxy IPs or networks. This
  applies to `uvicorn src.main:app` and `python -m src.main`.

After deployment, check through each HTTP and WebSocket route that two distinct
legitimate clients retain distinct addresses and that a direct untrusted peer's
forwarded header is ignored. Perform these checks in a controlled environment.
