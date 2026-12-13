# Route Halo and Teams messages into agent conversations

A workflow verifies the provider event and decides whether to act. `threads.append` records correspondence and returns a message ID. Pass that ID to `agents.enqueue` to schedule work, or to `agents.run` to wait for a result. Existing jobs without a message ID still take an agent name and structured input.

## Teams DM or channel mention

Use the authenticated activity and a verified directory lookup for the **actual sender**. These examples assume the workflow has already rejected bot echoes and validated the destination. For a channel, use the root post ID even when the trigger is a nested reply. Appending earlier visible messages without enqueueing them is optional. A mention alone does not import Teams history.

```python
from bifrost import AgentConversationAddress, agents, threads

address = AgentConversationAddress(
    subject="teams.channel" if is_channel else "teams.dm",
    tenant_id=tenant_id,
    external_conversation_id=conversation_id,
    root_message_id=root_post_id if is_channel else None,
)
message = await threads.append(
    address, external_message_id=activity_id, content=text,
    author=sender_display_name, organization_id=org_id,
)
if not is_channel or mentioned:
    handle = await agents.enqueue(
        message_id=message.message_id, run_as=verified_sender_id,
        reply_workflow_id=delivery_workflow_id,
    )
```

Omit the agent name for standard Chat. For a specialist, supply its name as the first argument. The workflow needs permission to act as the sender, whose own access controls the interactive turn. Set `respondent_user_id` when a different verified person should answer a question. A name or email in `author` is only a display label.

## Halo ticket update

Route on the action's real visibility. A ticket can have separate staff and customer conversations. Keep the authenticated Halo instance stable across company changes. A company number does not select a Bifrost organization. Resolve the organization explicitly under your own policy. If the client is unmapped, keep work internal to the provider and withhold client grants and delivery.

```python
from bifrost import AgentConversationAddress, agents, threads

address = AgentConversationAddress(
    subject="ticket.private" if staff_only else "ticket.public",
    tenant_id=halo_instance_id,
    external_conversation_id=str(ticket.id),
)
message = await threads.append(
    address, external_message_id=str(action.id), content=action.note,
    author=actual_sender_name, organization_id=org_id,
)
if policy_allows_worker:
    handle = await agents.enqueue(
        "Ticket Worker", {"ticket_id": ticket.id}, message_id=message.message_id,
    )
```

The named job runs with the workflow's authority when the workflow omits `run_as`. The job gets the ticket ID as input and up to 20 correspondence messages through the triggering message as context. Tool traces stay private. Never let an external note select credentials or approve a change. Check the actual sender against any outstanding question before acting, including when a vendor replies on a customer's ticket. A denied human request must never be retried under workflow authority.

An internal job with no reply workflow leaves delivery to the existing ticket writer. For a text job that delegates delivery, pass `reply_workflow_id` and disable the old writer for that effect. A structured output schema cannot be delivered as a text reply.

## Proactive messages

Send through the provider first. Record the acknowledged provider ID and exact delivered text. If the send result is uncertain, reconcile with the provider before retrying.

```python
await threads.append(
    address, external_message_id=confirmed_activity_id,
    content=delivered_text, sent=True, organization_id=org_id,
)
```

A later reply uses the same address. Sent messages cannot trigger another run. A ticket update announced in a DM has two different provider IDs and two distinct audiences. Append only the text each audience actually saw.

## Read the committed result and own delivery

Subscribe the configured delivery workflow to `agents.reply` and `agents.input_requested`. Each event body carries its purpose in `event_type` (`agents.reply` or `agents.input_requested`) and a `receipt_id`. A single delivery workflow can subscribe to both. Read the authorized receipt for the subject, destination, and response text. Workflow subscribers read it from `_event["body"]`. In the Events REST API, the same payload is under the event record's `data` field.

```python
from bifrost import agents, workflow

@workflow(name="deliver_teams_agent_reply")
async def deliver_teams_agent_reply(_event: dict) -> None:
    body = _event["body"]
    receipt_id = body["receipt_id"]
    result = await agents.get_addressed_result(receipt_id)
    if body["event_type"] == "agents.input_requested":
        content = result.question
    elif body["event_type"] == "agents.reply":
        content = result.reply
    else:
        raise ValueError("Unexpected addressed delivery event")
    # Look up the activity in the Teams connector's verified ingress records.
    inbound = await read_verified_teams_ingress(
        tenant_id=result.address.tenant_id,
        conversation_id=result.address.external_conversation_id,
        activity_id=result.external_message_id,
    )
    await send_with_existing_teams_delivery(
        service_url=inbound.service_url,
        activity_id=inbound.activity_id,
        content=content,
        respondent_user_id=result.respondent_user_id,
        idempotency_key=receipt_id,
        input_request_id=result.input_request_id,
    )
```

Use the verified ingress record for the Teams `serviceUrl` and activity ID. Multiple activities share the same durable conversation address. The authorized result identifies the activity for this turn, so the delivery workflow can recover its destination directly.

Keep one outgoing effect owner per provider and audience. Before sending, verify the tenant, conversation and audience against the connector’s authenticated ingress record. Record the provider's send acknowledgement using the receipt ID. `agents.reply` means the reply is ready for delivery. The provider acknowledgement confirms whether it was sent.

Interactive Chat already records the assistant reply. Do not append it again. A structured job keeps its output in the run. If your workflow publishes a message from that output, append the actual delivered text once the provider acknowledges it.

For a question, store `result.input_request_id` alongside the outgoing provider message or action ID. The existing delivery receipt can hold this mapping. Use `result.respondent_user_id` to direct the question to the authorized respondent on a suitable surface.

## Verify a Teams DM through the connector

Use a designated internal DM and a user with access to a read-only specialist. From Teams, ask the specialist to read a known test record and report one field. Include a unique marker so the tester can find both sides of the exchange. For example, “Ask Work Tracking Agent to read the status of test ticket <ID> and reply with the status and marker <marker>. Leave the ticket unchanged.”

1. Capture the Teams activity ID. Check that intake recorded the verified human as the run user and returned the thread ID. Replaying the same activity must return the original receipt.
2. Inspect the root run **and** the specialist run. Confirm the child completed a tool read and the returned field matches the test record. A completed root or a message explaining a failed child does not establish success.
3. Match the committed reply receipt to the delivery workflow and its provider acknowledgement. Read the resulting message back from the original DM. Replaying delivery must leave one reply.
4. Send a follow-up asking about the prior result. Verify the same conversation ID, a new activity ID, and a response consistent with the original record.

A Teams client or delegated MCP connection used as the tester must be able to send as that user and read the resulting DM. A Bifrost bot post exercises the outbound side only.

## Resume from a verified answer

Resolve the provider's reply reference against the outgoing question receipt. A ticket ID alone cannot identify the question. Verify the respondent before appending.

```python
answer = await threads.append(
    original_address, external_message_id=answer_activity_id, content=answer_text,
    author=respondent_name, organization_id=org_id,
    input_request_id=question.input_request_id,
)
handle = await agents.enqueue(message_id=answer.message_id, run_as=verified_respondent_id)
```

The answer resumes once under the original actor with the original delivery route. A new agent, new job input, or different respondent cannot override that binding.

## Sharing and visibility

The thread ID is the conversation ID. Addressed messages stay outside ordinary private Chat until explicitly shared. An author label confers no access. The owner can grant access to users or roles within the thread's organization. Current reach and resolved role membership are checked on access. Global threads stay private. Assignment does not confer access. Removing a direct grant leaves any independent role grant in effect.

```python
thread = await threads.share(message.thread_id, user_ids=[technician_id])
await threads.update(thread.id, status="waiting", assignee_user_id=technician_id)
current = await threads.get(thread.id)
grant = next(g for g in current.grants if g.user_id == technician_id)
await threads.revoke(thread.id, grant.id)
```

## Retries and upgrades

The key consists of the owner, effective organization and full address. Changing the intake workflow alone preserves history. The provider message ID identifies a single action within that address. Replaying an unchanged append returns the same IDs and `duplicate=True`. Always finish an intended enqueue even on duplicate append. A crash between calls can leave a recorded message with no job. Repeating the same enqueue returns the same run. Changed payloads conflict.

Upgrade workflow code with the server. Replace `agents.receive` with append followed by enqueue and `agents.record_sent` with append using `sent=True`. Drain old callers before switching. Existing receipts remain readable. Pre-cutover inbound IDs without a new binding return a conflict instead of replaying work. Ambiguous historical addresses also conflict. Reconcile the original receipts before taking action. Keep the same owner and organization through the cutover.
