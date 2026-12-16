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

## Shared correspondence

A native Chat run generates a short title after the first successful response. The first share makes a connector thread visible in Chat, so it queues a `chat.presentation` platform job even if no agent ever runs. A connector can record unshared messages without sending them to a model. Until a title is available, Chat uses an excerpt from the opening message the reader can see.

The source badge has a separate lifetime. Generate the label, icon and color from the connector subject alone. Store them once per organization, connector owner and exact subject. The source prompt never receives message text, sender details, tenant IDs or external conversation IDs. Only predefined icons and color tokens are accepted. The badge does not authenticate the sender or participate in address matching.

Opening an older conversation with missing details requests only the missing fields. Browsing Recents does not submit a backlog of old conversations to a model. Different readers can observe their own jobs. Database locks serialize generation and the worker checks the stored fields again before using the model. Updating display details preserves the original activity timestamp. An owner can explicitly request regeneration with `POST /api/chat/conversations/{conversation_id}/presentation?regenerate=true`. Replacing the source style updates every matching thread in that scope. Shared readers cannot request replacement.

Use the ordinary Chat message layout without a composer. Preserve supplied authors and show every reply separately. The reader grant does not expose private tool calls, results or agent events. Never infer a run, an agent identity or a duration from adjacent replies. In native Chat, count recorded tool calls once by call ID and display elapsed time only when the run supplies a duration.

## Next acceptance slices

1. **Harness tools for threads.** Expose lookup of visible threads and child status, a follow-up addressed to an existing child, and a receipt for its result through the same services as Chat. Start with “find the Northbank review and tell its specialist the customer replied.” Reuse the child and its original authority, accept a retried follow-up once, and verify a child-only participant cannot read the parent. Personal filing and snoozing should use the caller’s own preferences.
2. **Shared work.** Use a space scoped to the selected organization, with explicit grants to named people and existing roles. The owner manages membership. Test direct grants and role grants independently, including removal. File private chats alongside shared assignments while keeping their visibility independent. Give each assignment a source reference, an owner, a next actor and a link back to the event or conversation that caused it. Prove that two people can see the same ticket with different personal next actions, and that neither can open the other’s private discussion.
3. **Rules and receipts.** Let an authorized manager teach an existing intake subscription what to prioritize. A verified customer reply should advance the same assignment once. From the item, show the instruction revision, source event and reason. Use the same work operation from a scheduled review or a workflow without requiring a Chat turn. Exercise this with both a Service ticket and a Bifrost pull request before generalizing the queue or App SDK.
4. **Cross-channel operation.** Confirm real sender mapping, reply destination and provider acknowledgement in each intended Halo and Teams configuration. A committed Bifrost reply receipt is a different milestone from delivery by the provider. Preserve the original execution authority on resume.
5. **Personal execution.** Surface the connection a workflow or agent actually needs and allow a task to target a selected enrolled computer. Verify what the operator sees if the computer is offline or access is revoked.

Scoped memory is a separate change. Filing, ordering and inspecting work must continue to function with memory disabled.

## Interaction review against the saved spike

The reference is the final `design/agent-conversations` worktree, including its uncommitted preview files. Some of the most recognizable screens there read from `/api/dev/workspaces`. The table tracks what a person can actually do in native Chat and where a further port is needed. The archived phone screenshot, `docs/architecture/agent-chat-phone-queue.png` in that worktree, shows the shared queue layout. On each row the colored space icon, source reference, provider, and priority sit *above* the next action, with the ticket title underneath. In personal Chat lists the title comes first and the space and label sit underneath. Preserve both layouts when the shared queue returns.

| Daily action | Native Chat | Remaining acceptance |
| --- | --- | --- |
| Recognize a chat at a glance | Recents and Next Up put the title first and the space and personal label together underneath. Space icons and their colors come from the saved appearance. | Show an authorized source reference and shared state on a work-bound thread once those fields exist. Keep personal labels independent of ticket priority. |
| Organize without opening a chat | Right-click, the keyboard context menu, and the visible touch menu act on the chosen row. Pin, snooze, label, filing, and delete confirmation use the existing Chat actions. Snoozed rows show their return time. | Offer the same personal organization actions from the open thread header on small screens. Restore a visible drop target during drag and focus the moved row after a section change. |
| Choose what to work on | Next Up preserves a person's manual order, including after reload. A selected space narrows Recents and Next Up. | The spike also showed Suggested, Your Turn, and Everyone with an owner, a next actor and a reason. Port the shared assignment read model and grants before recommending or ranking other people's work. |
| Find an older conversation | Search matches titles, agents, previews, personal labels and space names in the loaded conversations. Marked chats are loaded beyond the normal recent window. | Restore server-side search for unmarked threads outside that window, and remember collapsed sections per signed-in account. |
| Manage a space | A person can create, style, rename and remove a private space. Removing it preserves its conversations. | The spike had members, role grants and counts of tasks that needed attention. Prove independent task and transcript permissions before offering shared membership. |
| Navigate a busy thread | The desktop sidebar can resize. Narrow screens use a dismissible sheet. The parent turn expands a specialist's request and result and links to its authorized run. | Restore outline jumps, parent-row child activity, and an all-spaces task view filtered to the viewer. Verify returning from a child preserves the parent position. |
| Understand a decision | The authorized run inspector exposes execution history. | Restore the item-level applied instruction, revision, actor, time, source event and result. Editing an instruction should leave earlier decisions explainable. |
| Use Chat as an installed app | Chat owns a standalone manifest and mobile navigation. Keyboard operation and phone-sized browser layouts can be tested independently. | Exercise the installed iOS app and software keyboard on a device before claiming device parity. |

A plain-language scheduling example can exercise a real child invocation using a scripted local model. Its scheduling answer is synthetic. The prompt in an earlier saved sample includes `[fixture:delegate]`, which was a test-driver convention. Ordinary Chat chooses tools through the active model and its permitted capabilities.

### Reproducing the review

From this worktree, the following selections exercise the affected screens, the deterministic child response, and the private-space persistence boundary.

```bash
./test.sh client unit src/components/chat/{ConversationRecord,ChatSpacesNav,ChatLayout,ChatSidebar,ChatStartWorkList,ChatConversationSpaceMenu,ChatInstallMetadata,ChatSpecialistActivity,ChatSnoozeDialog,useChatWorkPreferences,useChatSpaces}.test.tsx
./test.sh client e2e e2e/chat-spaces.admin.spec.ts e2e/chat-persistence.admin.spec.ts
./test.sh tests/unit/test_scheduler_fixture_server.py tests/e2e/api/test_chat.py::TestChatSpaces::test_creates_renames_and_assigns_private_spaces -q
./test.sh quality api
(cd client && npm run tsc && npm run lint)
```

In the seeded preview, open the Northbank scheduling thread, expand the specialist, right-click a different chat, then use Shift+F10 on a space. On a phone, open the sidebar and use the visible space menu. Check the space glyph, title, personal label and return time independently of hover. A full installed-device run and the shared assignment scenarios remain separate acceptance work.
