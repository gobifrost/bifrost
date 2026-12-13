# Route Halo and Teams messages into agent conversations

This describes the development candidate. For the workflow decisions,
see [SDK scenarios](../plans/agent-sdk-scenarios.md). The examples assume an
authenticated provider event. Delivery helpers belong to the connector.

Record a message once with `threads.append`. When policy calls for a run,
pass the returned `message_id` to `agents.enqueue`. Use `agents.run` to wait
for a result. An append alone never dispatches an agent.

The caller's identity, effective organization and provider address determine
continuity. Changing only the intake workflow preserves the conversation.
The external message ID identifies a single action within it. The optional
`author` label grants no authority. For interactive workflow turns, verify the
sender and supply the matching Bifrost user ID as `run_as`.

### Halo staff note and external vendor automation

Keep staff and customer visibility separate with different `subject` values.
The stable Halo instance is `tenant_id`. A company number does not select a
Bifrost organization. Only admit a conversational staff turn when the action
is staff-visible and the connector has mapped the author to a verified active
staff user. Do not treat a vendor, customer, or an unmapped author as staff.

```python
from bifrost import AgentConversationAddress, agents, threads

if not note.staff_only or verified_active_staff_user_id is None:
    raise ValueError("Expected a verified private staff action")

address = AgentConversationAddress(
    subject="ticket.private",
    tenant_id=halo_instance_id,
    external_conversation_id=str(note.ticket_id),
)
message = await threads.append(
    address,
    external_message_id=str(note.action_id),
    content=note.text,
    author=note.author_display_name,
    organization_id=resolved_org_id,
)

# Run this after either a new or duplicate append. It safely fills a crash gap
# between recording the inbound action and binding its run.
run = await agents.enqueue(
    "Ticket Worker",
    message_id=message.message_id,
    run_as=verified_active_staff_user_id,
    respondent_user_id=verified_technician_user_id,
    reply_workflow_id=halo_delivery_workflow_id,
)
```

Resolve `resolved_org_id` from verified connector routing. Do not derive it
from a ticket or company value supplied in message text. The calling workflow
needs authority to act as `verified_active_staff_user_id`. An unavailable or
out-of-scope author is rejected. Do not turn that rejection into workflow
automation.

If the Worker requires the ticket to be assigned before it starts, pass
`hold=True` to the named, message-bound `agents.enqueue` call above. Bifrost
checks the caller, employee, destination, and agent before returning the run
ID. A held run cannot reach a Worker. Save the ID with the ticket action,
check that the returned status is `held`, claim the ticket, and call
`await agents.start(run.run_id)` after Halo confirms the claim. Repeating start for the same run cannot dispatch a second Worker.

A denial while requesting the hold leaves the ticket alone. If Halo times out
while assigning it, keep the run held and read back the assignment before
deciding whether to start. Retry from the admitting workflow under the same
connector identity. Check the start result and the final run status.
An abandoned hold expires under the agent run timeout policy. Access may be
revoked after admission. Reconcile the original claim if the
run cannot proceed. A generic enqueue with the same action or a different
identity would lose that relationship.

For a vendor's verified public reply, record the actual author. If policy
permits, queue a named Worker under workflow authority. Keep the ticket
writer responsible for outbound effects in this example. A vendor cannot
confirm a customer's decision simply by replying on the same ticket.

```python
if not vendor_action.is_public:
    raise ValueError("Private correspondence cannot enter the public thread")

vendor_message = await threads.append(
    AgentConversationAddress(
        subject="ticket.public",
        tenant_id=halo_instance_id,
        external_conversation_id=str(ticket.id),
    ),
    external_message_id=str(vendor_action.id),
    content=vendor_action.note,
    author=vendor_action.author_display_name,
    organization_id=resolved_org_id,
)
if vendor_policy_allows_worker:
    job = await agents.enqueue(
        "Ticket Worker",
        {"ticket_id": ticket.id},
        message_id=vendor_message.message_id,
    )
```

Supplying structured `input` makes this an internal job. A structured job must
name an agent and cannot ask a respondent or deliver a schema result as a text
reply.

### Teams DM or channel mention

Use the verified Entra tenant and the authenticated sender. A channel address
requires its root post ID, including when the inbound activity is a reply.
Only append messages the provider actually exposed. A mention does not import
the rest of a channel.

```python
address = AgentConversationAddress(
    subject="teams.channel" if activity.is_channel else "teams.dm",
    tenant_id=activity.entra_tenant_id,
    external_conversation_id=activity.channel_or_chat_id,
    root_message_id=activity.root_post_id if activity.is_channel else None,
)
message = await threads.append(
    address,
    external_message_id=activity.id,
    content=activity.text,
    author=activity.sender_display_name,
    organization_id=resolved_org_id,
)
if not activity.is_channel or activity.mentions_bifrost:
    run = await agents.enqueue(
        message_id=message.message_id,
        run_as=verified_sender_user_id,
        reply_workflow_id=teams_delivery_workflow_id,
    )
```

Ignore provider echoes before appending them as inbound. If the connector sends
a proactive Teams or Halo message, append it only after a provider
acknowledgement and set `sent=True`. Sent messages cannot be enqueued.

```python
await threads.append(
    address,
    external_message_id=provider_send_ack.id,
    content=delivered_text,
    author="Bifrost",
    sent=True,
    organization_id=resolved_org_id,
)
```

## Deliver replies and questions

`reply_workflow_id` opts an addressed run into provider delivery. Subscribe
that workflow to both `agents.reply` and `agents.input_requested`. The event
only means that Bifrost committed a result. The connector owns the one
outbound effect and must record or reconcile the provider acknowledgement.

```python
from bifrost import agents, workflow

@workflow(name="deliver_teams_agent_output")
async def deliver_teams_agent_output(_event: dict) -> None:
    body = _event["body"]
    result = await agents.get_addressed_result(body["receipt_id"])
    if result.address.subject not in {"teams.dm", "teams.channel"}:
        raise ValueError("Unexpected provider")
    content = result.question if body["event_type"] == "agents.input_requested" else result.reply
    if not content:
        raise ValueError("Expected text output for the addressed delivery event")

    # Resolve the endpoint from connector-authenticated ingress, never from
    # externally supplied text. result.external_message_id is the admitted
    # inbound action to reply to.
    ingress = await read_verified_teams_ingress(
        tenant_id=result.address.tenant_id,
        conversation_id=result.address.external_conversation_id,
        root_message_id=result.address.root_message_id,
        activity_id=result.external_message_id,
    )
    await send_teams_once(
        ingress=ingress,
        text=content,
        idempotency_key=body["receipt_id"],
        respondent_user_id=result.respondent_user_id,
        input_request_id=result.input_request_id,
    )
```

Only the address owner or that configured delivery workflow can read a receipt.
Persist `input_request_id` with the provider message that carried a question.
When the verified respondent answers that exact message, append the answer to
the original address and then enqueue its message. The continuation locks the
original run's agent, acting authority, and delivery workflow. Do not provide
a new agent, structured input, output schema, or a different delivery workflow.

```python
answer = await threads.append(
    original_address,
    external_message_id=answer_activity_id,
    content=answer_text,
    author=respondent_display_name,
    organization_id=resolved_org_id,
    input_request_id=question_input_request_id,
)
continued = await agents.enqueue(
    message_id=answer.message_id,
    run_as=verified_respondent_user_id,
)
```

Reject an answer whose provider reference, address, organization, or verified
respondent does not match the outstanding request. A duplicate append and
enqueue return the same durable records. A second, distinct answer after the
question closes conflicts.

## Share and manage a thread

The `thread_id` returned by `append` is the addressed conversation ID. The
owner may grant an organization-scoped user or role access, revoke one grant,
and set the status to `open`, `waiting`, or `done`.

```python
thread = await threads.share(message.thread_id, user_ids=[technician_user_id])
await threads.update(thread.id, status="waiting", assignee_user_id=technician_user_id)
current = await threads.get(thread.id)
direct_grant = next(grant for grant in current.grants if grant.user_id == technician_user_id)
await threads.revoke(thread.id, direct_grant.id)
```

## Current sharing and status limits

- Only the address owner can share, revoke, or update status and assignment.
  An assignee gains no access merely by being assigned. They must already have
  a valid grant.
- Only the address owner can bind a new ordinary message to a run. A read
  grant gives no authority to claim a trigger, retrieve a result or deliver it. Granted users see an addressed thread as read-only in
  native Chat. Correspondence excludes tool calls and tool results.
- Grants are checked with the recipient's current organization reach and role
  membership. Global threads cannot be shared. External users can be granted
  only `ticket.public` threads.
- The current candidate has no standalone lookup by external address, status
  transition receipt, optimistic revision argument, or status-triggered
  provider action. `threads.get` returns metadata, not a general transcript
  or delivery ledger.

## Retries and migration from predecessor APIs

`threads.append` is idempotent for the same address, external message ID, and
payload. It returns `duplicate=True` on replay. If the original inbound event
required a run, repeat its enqueue even on a duplicate append. The enqueue is idempotent for the same admitted
message and request. A changed payload, a direction collision, or an
ambiguous historical address conflicts instead of replaying uncertain work.

Migrate a connector in this order:

1. Replace `agents.receive(...)` with `threads.append(...)`, then
   `agents.enqueue(message_id=...)`.
2. Replace `agents.record_sent(...)` with `threads.append(..., sent=True)`
   after the provider acknowledges the message.
3. Keep the old connector delivery owner until the new delivery workflow has
   subscribed to both result topics and has reconciled its provider receipts.
4. Drain old callers before switching ingress. Pre-cutover inbound receipts
   without a stored message binding intentionally return a conflict rather
   than create a new run.

Old address rows may retain a historical `connection_id` internally, but new
SDK addresses do not set it. If multiple historical bindings match the same
modern address, resolve that ambiguity before retrying.

## Resolve the organization and directory identity once

Use the authenticated provider tenant or company ID to select an exact
integration mapping. Resolve sender addresses from a trusted directory entry
after checking the provider subject and account status. Never use a display
name, message text, or an unverified email header to select a user.

```python
from bifrost import integrations, users

mapping = await integrations.require_mapping(
    "Microsoft", verified_tenant_id, instance=connection_instance,
)
sender = await users.require_active(
    verified_directory_emails, organization_id=mapping.organization_id,
)
```

A missing, ambiguous or global mapping stops routing. This lookup does not
change workflow scope. Use the returned organization for append and the
sender ID for interactive execution. The directory lookup accepts only a
single active home-organization match. Conflicting aliases stop the turn.
A cross-organization technician needs a separately verified staff identity
and authority in the destination organization. Neither helper grants access.

## Open the Teams activity from a workflow tool

Expose `teams_open_activity_context()` to the specialist with no arguments.
Inside the tool, import `context` with `from bifrost import context` and
read `context.thread_trigger`.
For an addressed interactive turn it contains the verified
`address`, `external_message_id` and `organization_id` for the inbound
message. Bifrost resolves these from the calling agent run's intake receipt
and follows delegated specialist runs under the same actor and organization.

Use the full address and activity ID to load the connector's saved provider
receipt. Verify its tenant, conversation, channel root, organization and
sender against the trigger and current workflow identity. Resolve a quoted
notification from that receipt and the connector's acknowledged delivery
record. Check the caller's ticket access before returning ticket details.
If the trigger, matching receipt or authority is missing, stop the action.

Store the user's text in the shared conversation. Keep the service URL,
provider envelope and routing identifiers in the connector receipt and out
of tool results. Before granting access to a historical Teams thread,
inspect its existing messages for routing envelopes written by older intake.
