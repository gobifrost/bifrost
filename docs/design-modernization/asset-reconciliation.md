# Component evidence reconciliation

The original design review covered 64 routes in 14 families and 578 assets (151 page modules, 53 primitives and 374 feature components). These figures describe the historical inventory. Reviewers checked each asset against its source, rendered evidence and behavior tests.

To check reachability, follow static and lazy imports from the router, the global App and `main.tsx`. Include the public runtime registries, which expose hover-card and slider. The global entry point loads Toaster and OrgScopeQueryInvalidator.

We kept four reusable components without current consumers. See the [retention decisions](retained-component-review.md).

- `client/src/components/ui/verdict-toggle.tsx`
- `client/src/components/agents/Chip.tsx`
- `client/src/components/agents/KVList.tsx`
- `client/src/components/agents/MetaLine.tsx`
