# Retained component review

MTG-Thomas identified these unmatched components in the #1801 client-cleanup review. Static imports, lazy page bindings and runtime exports confirm that four generic primitives have no current render path, but their stable, domain-neutral interfaces make them worth retaining. Related imports between retained files do not make that subtree a live page.

The remaining page- or API-specific candidates were removed on 2026-12-27: ExecuteForms, QueueSection, FleetStats, NeedsReviewCard, AppUpdateIndicator, NewVersionBanner, ChangesList, ConflictResolutionBanner, FieldsPanel, FormInfoPanel, OAuthConnectionCard, RefreshJobStatus, CronTester and DocumentQueryPanel. The unused OAuth refresh-status hook was removed with its only component consumer. GenerationModelSettings, ModelCapabilityEditor, the old `components/editor/FileTree*` files and the old user dialogs had already been removed or moved; the live file tree is `components/file-tree` and remains in active use.

| Retained files | UI evidence and disposition |
| --- | --- |
| verdict-toggle | verdict96468: six theme/width keyboard/click up/null/down callbacks, pressed/disabled state, narrow44px targets and reduced-motion feedback. Six tests passed. Its generic three-state value/onChange contract remains useful outside the former review route. |
| Chip, KVList, MetaLine | Final54982: four theme/width long-label/identifier, zero/missing metadata and bounds cases; semantic tokens, complete values and responsive description layout. Nine tests passed. These are domain-neutral metadata layout primitives, so they remain available for future consumers. |

The slider is public through bifrost-runtime rather than unmatched. The live `components/file-tree` is separately covered by editor acceptance and is not part of this retained set.

No real accounts, workflow executions or provider mutations were performed by the historical fixtures. The retained primitives retain their focused evidence; scoped lint and exact-candidate validation remain required.
