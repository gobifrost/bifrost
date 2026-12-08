# Native Chat workspace

The ordinary Chat route remains the entry point for a new conversation. A person can file their own conversations in Bifrost or Service, open a specialist’s finding inside its parent turn, and use the run inspector for more detail. The names Bifrost and Service in the development instance are sample spaces.

## What owns each piece

| Question | Source of truth |
| --- | --- |
| What did the person or agent say? | The existing conversation and its messages. |
| What ran, and what may this person inspect? | The existing run, invocation and viewer projections. Showing a finding in the parent does not grant access to its child’s audit detail. |
| Where did I file this chat? | Its space ID. The current space and conversation both belong to the caller. Removing a space unfiles its chats. |
| What did I bring forward or snooze? | Revisioned preferences belonging to the signed-in user. Reordering a personal list does not assign work to anyone. |
| What should happen to a Halo ticket or GitHub issue? | The connected system owns the underlying record. The private spaces in this slice do not prescribe intake or automate source changes. |

## Next acceptance slices

1. **Shared work.** Use a space scoped to the selected organization, with explicit grants to named people and existing roles. The owner manages membership. Test direct grants and role grants independently, including removal. File private chats alongside shared assignments while keeping their visibility independent. Give each assignment a source reference, an owner, a next actor and a link back to the event or conversation that caused it. Prove that two people can see the same ticket with different personal next actions, and that neither can open the other’s private discussion.
2. **Rules and receipts.** Let an authorized manager teach an existing intake subscription what to prioritize. A verified customer reply should advance the same assignment once. From the item, show the instruction revision, source event and reason. Use the same work operation from a scheduled review or a workflow without requiring a Chat turn. Exercise this with both a Service ticket and a Bifrost pull request before generalizing the queue or App SDK.
3. **Cross-channel operation.** Confirm real sender mapping, reply destination and provider acknowledgement in each intended Halo and Teams configuration. A committed Bifrost reply receipt is a different milestone from delivery by the provider. Preserve the original execution authority on resume.
4. **Personal execution.** Surface the connection a workflow or agent actually needs and allow a task to target a selected enrolled computer. Verify what the operator sees if the computer is offline or access is revoked.

Scoped memory is a separate change. Filing, ordering and inspecting work must continue to function with memory disabled.
