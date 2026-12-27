# Agent SDK scenarios for the current candidate

This concise walkthrough reconciles the current thread-SDK dev candidate with
the service-review scenarios. The SDK examples are maintained in
[the addressed-agent intake runbook](../runbooks/addressed-agent-intake.md).

## Built today

The current candidate separates provider correspondence from execution:

1. A connector verifies the provider event, audience, sender, and organization
   routing.
2. It records the exposed text with `threads.append`.
3. If policy requires execution, it binds one run to the returned `message_id` with `agents.enqueue`.
4. An opt-in delivery workflow receives a committed result event, retrieves the
   authorized receipt, and owns the provider send.

The API uses `external_message_id` as the provider-action idempotency key.
Repeating the identical append returns the same message, and repeating the
identical enqueue returns the same run binding. Changed payloads, direction
collisions, or ambiguous historic addresses conflict rather than replaying
uncertain work.

### Halo

For a verified staff-only Halo action, use a `ticket.private` address and pass
the verified, active staff user as `run_as`. A staff action without that mapping
is rejected. It must not silently become automation. The detailed example is
in the runbook.

For a verified public vendor reply, record `ticket.public` correspondence. A
connector policy may start a named Worker with structured ticket input and no
`run_as`. This is workflow-authorized automation, not vendor impersonation.
It is a separate permitted path, never a fallback for a denied staff action.

### Teams

Use the verified Entra tenant and channel or chat ID. A `teams.channel` address
also requires the root post ID. A channel connector may gate execution on its
configured engagement condition. A DM is its own address. Provider echoes are
not new inbound correspondence. Record an outbound message only after the
connector has a provider acknowledgement, with `sent=True`.

### Replies and questions

Text delivery is opt-in through `reply_workflow_id`. Its delivery workflow
subscribes to `agents.reply` and `agents.input_requested`, reads the result
with `agents.get_addressed_result(receipt_id)`, and performs the one provider
send. A committed event is not proof of provider delivery. The connector keeps
the send receipt and reconciles uncertain outcomes.

When a designated respondent answers a delivered question, resolve that
provider reply to the stored `input_request_id`, append it to the same address,
and enqueue the returned message as the verified respondent. The continuation
keeps the original agent, acting authority, and delivery workflow.

An authorized workflow tool reads the triggering provider message from
`context.thread_trigger`. A delegated specialist gets the same reference
when it runs as the original sender in the same organization. The Teams
connector can open the verified activity with a zero-argument tool, then
resolve a quoted ticket notification from its stored delivery receipt.
The provider routing envelope stays outside the shared conversation.

### Sharing and status

The address owner may share an organization-scoped thread, revoke a grant, and
set `open`, `waiting`, or `done` plus one assignee. Assignment grants no access:
the assignee must already have access. Grants are checked against current reach
and role membership. Global threads cannot be shared. External readers are
limited to explicitly shared `ticket.public` threads.

Readers see shared correspondence as read-only in native Chat, without tool
calls or tool results. Only the address owner can start a run on an ordinary inbound message.
A designated respondent can answer a pending question. Sharing grants no
right to claim a message, retrieve a result, configure delivery, or change status. `threads.update` is owner-managed metadata. It has no
expected revision, status transition receipt, notification, provider action,
search, binding lookup, or generic transcript API.

### Migration from predecessor calls

| Earlier call | Current candidate replacement |
| --- | --- |
| `agents.receive(...)` | `threads.append(...)`, then `agents.enqueue(message_id=...)` |
| `agents.record_sent(...)` | `threads.append(..., sent=True)` after provider acknowledgement |

Historical addresses can retain a `connection_id` for receipt compatibility.
New addresses do not supply it. A pre-cutover receipt without a stored message
binding cannot be safely replayed, so reconcile its original receipt instead.
