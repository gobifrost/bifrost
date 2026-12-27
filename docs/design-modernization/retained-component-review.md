# Retained component review

[Thomas identified 18 candidates](https://github.com/gobifrost/bifrost/issues/1801). We checked static imports, lazy page bindings and public runtime exports. Four components have reusable interfaces and focused tests.

| Component | Reason to keep it | Historical evidence |
| --- | --- | --- |
| VerdictToggle | Any review can use its three states and keyboard controls. | verdict96468 covered pressed and disabled states, 44 px targets and reduced motion. |
| Chip, KVList, MetaLine | These components display labels, values and identifiers without a specific API or page dependency. | Final54982 covered long labels, missing and zero values, theming and responsive layouts. |

All 15 tests for these four components passed during cleanup.

## Removed components

We removed 14 unused components tied to specific pages or APIs.

- ExecuteForms
- QueueSection
- FleetStats
- NeedsReviewCard
- AppUpdateIndicator
- NewVersionBanner
- ChangesList
- ConflictResolutionBanner
- FieldsPanel
- FormInfoPanel
- OAuthConnectionCard
- RefreshJobStatus
- CronTester
- DocumentQueryPanel

We also removed the OAuth refresh status hook after removing its only consumer. GenerationModelSettings, ModelCapabilityEditor, the old editor file tree and the old user dialogs had already moved or been removed. The active file tree lives under `components/file-tree`. The public runtime still exports the slider.
