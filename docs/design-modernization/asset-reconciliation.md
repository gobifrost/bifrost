# Component evidence reconciliation

The64 routes and14 families are UI Verified. The per-source inventory contains151 page modules,53 primitives and374 feature components (578 total). All578 asset records are now UI Verified. Existing isolated evidence was reconciled with final consumer acceptance, and23 legacy evidence fields were normalized into rendered_proof. Each asset retains route/global ownership metadata. Reachability identifies consumers; acceptance also requires the linked reviewed source, rendered evidence and behavior checks.

Scratch ownership map: /tmp/bifrost-design-review/component-consumers.json. It resolves52 route modules (including lazy bindings,0 misses) plus main.tsx/global App. The main entry point matters for Toaster and OrgScopeQueryInvalidator. Public runtime registries also make hover-card and slider reachable.

The four files below have no detected path from those roots, but remain as reusable client primitives. Their compatibility intent and isolated evidence are reconciled in retained-component-review.md. This list does not mean four reachable pages remain undesigned.

- `client/src/components/ui/verdict-toggle.tsx`
- `client/src/components/agents/Chip.tsx`
- `client/src/components/agents/KVList.tsx`
- `client/src/components/agents/MetaLine.tsx`

The full client suite passed453 files /2690 tests before the final retained repairs. The final13 focused tests pass, along with21 API/compiler boundary tests. Exact-candidate pre-pr reruns the broad client/backend/live-smoke checks after commit.
