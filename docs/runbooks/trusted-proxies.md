# Client addresses behind proxies

Bifrost derives each request's client address from trusted proxy hops. The
address keys login and other authentication rate limits, and it is recorded
on audit events, MFA trusted devices and webhook deliveries.

## How the address is chosen

`api/src/core/client_address.py` applies one rule to HTTP requests and
WebSocket connections:

1. If the direct TCP peer is not a trusted address, the peer is the client.
   `X-Forwarded-For` is ignored.
2. If the peer is trusted, `X-Forwarded-For` is read from right to left
   (multiple header lines are joined in order). Trusted entries are skipped and
   the first untrusted entry is the client. Entries to its left were written by
   the client and are never used.
3. If every entry is trusted, the leftmost one is the client (a LAN user). If an
   entry is not a valid IP address, the walk stops at the last trusted hop.

Trusted addresses by default:

| Range | Typical source |
|-------|----------------|
| `127.0.0.0/8`, `::1` | Loopback |
| `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` | Pod, service and Docker networks, private load balancers |
| `fc00::/7` | IPv6 unique-local |
| `169.254.0.0/16`, `fe80::/10` | Link-local |
| `100.64.0.0/10` | CGNAT, used by mesh and tailnet proxies |

No proxy addresses have to be tracked: Kubernetes pod and ingress addresses
change freely within these ranges. The bundled `client/nginx.conf` appends its
peer with `$proxy_add_x_forwarded_for`, which is what this rule expects. Any
proxy in front of it must also append to `X-Forwarded-For` rather than replace it.

## Who needs to set anything

Most installations need nothing. Bifrost trusts proxies on private addresses
automatically, which covers:

- the stock Docker Compose setup, including on a VPS with a public IP, because
  the bundled client container is the proxy;
- Kubernetes ingress controllers and service meshes;
- Cloudflare Tunnel, Traefik, nginx or Caddy running inside your network.

## `BIFROST_TRUSTED_PROXY_CIDRS`

Set this on the API only when a proxy with a **public IP address** sits in front
of Bifrost. The common case is Cloudflare's proxied (orange-cloud) DNS, or the
[Cloudflare frontend](cloudflare-frontend.md) Worker, pointed at a server's
public IP. Bifrost cannot tell such a proxy apart from any other internet host,
so without this setting every user behind it resolves to the proxy's address and
shares one login rate-limit bucket. Nothing else stops working. When this
happens, the API logs a warning at most once an hour that names the public
address and this setting. A Cloudflare Tunnel avoids the setting entirely.

The value is a comma-separated list of CIDRs, added to the defaults:

```bash
BIFROST_TRUSTED_PROXY_CIDRS="173.245.48.0/20,103.21.244.0/22,2400:cb00::/32"
```

Use the provider's published ranges and keep them current. For Cloudflare, use
the lists at <https://www.cloudflare.com/ips-v4> and
<https://www.cloudflare.com/ips-v6>. List only proxies
you operate or contract: a trusted hop's `X-Forwarded-For` entries are believed.
An invalid CIDR stops the API at startup with a settings validation error.
