# Agent history cutover

The cutover changes the writers for Chat, specialist continuations, and unattended agent runs together. Existing conversation and message UUIDs identify transcripts and receipts. A run identifies an execution attempt. The private model checkpoint, viewer receipt, and authorized execution audit have distinct readers.

On a fresh database, the historical prototype revision IDs lead directly to the cutover schema. On a database that ran those revisions, the migration retains the existing IDs, promotes specialist checkpoints and grants, and moves retired work tables into the `agent_history_spike` schema. When older rows allow more than one call-to-run pairing, the legacy transcript or run step remains readable with its original ID. The migration leaves the unknown association empty.

## Before upgrading

1. Record the deployed application version and Alembic revision. On a disposable copy, record the IDs of representative ordinary conversations, tool messages, headless run steps, and any specialist parent, child, open question, and finding.
2. Pause new Chat submissions, event admissions, and scheduled agent work. Allow admitted runs and video generation jobs to finish on the old version. Then quiesce the old workers and API writers. Confirm that the following query returns zero rows. The migration also checks this condition under a lock.

   ```sql
   SELECT id, status FROM platform_jobs
   WHERE job_type = 'chat.video_generation'
     AND status IN ('queued', 'running', 'waiting', 'cancel_requested');
   ```

3. Capture a consistent PostgreSQL custom-format dump and its checksum outside the database volume and Compose project. Preserve the matching application build and any referenced artifact storage. Restore the dump into a separate disposable PostgreSQL instance and open the recorded IDs with the old build. A checksum alone does not demonstrate recovery.
4. Keep external delivery disabled on rehearsal instances. Run the upgrade on a restored copy with the candidate build. Check a clean install and any applied historical revision that the deployment actually contains. An Alembic stamp alone does not reproduce historical data.

## Verify before reopening intake

Run the migration once with writers quiesced. Start the matching API and Worker binaries together. Verify the following through the normal application entry points.

- Open an existing Chat message link and compare stable IDs. Confirm visible tool receipts and bounded model results survive independently.
- Open a specialist child as its assigned respondent, then open its private parent as the same user. The child should be accessible and the parent should return 404. Open the parent as its owner. Check any preserved pending question against its original call and execution authority.
- Submit an ordinary tool-using Chat turn and run an unattended tool call. Verify the receipt, run-step audit, and recovered transcript use the canonical invocation. Replay a settled delivery and confirm the effect count stays constant.
- Restart the disposable API and Worker with the same restored database volume. Repeat the saved-link and audience checks. Exercise retention on a disposable copy, including an open child and its receipt.

If an input or checkpoint lacks verifiable historic authority, preserve the record for inspection. A saved transcript by itself is insufficient to resume a tool effect.

## Rollback

Before reopening intake, restore the independently verified pre-upgrade backup to a separate database and reconnect the matching old API and Worker together. Validate the recorded IDs and access checks before resuming admissions. The migration does not infer legacy writes from new results. If the new version has already accepted work, quiesce it and preserve that database as well. Reconcile accepted messages and external side effects before switching databases so a replay cannot repeat an action.
