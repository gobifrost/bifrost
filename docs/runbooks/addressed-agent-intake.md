# Route Halo and Teams messages into agent conversations

Keep provider verification, tenant lookup, and delivery in the existing connector workflows. After verification, use `agents.receive()` to start or continue a Bifrost conversation. Pass the selected Bifrost organization from trusted connector configuration or routing. An external company or tenant ID is part of the address and carries no authority to select a Bifrost organization.

Intake ends when the workflow receives its durable enqueue receipt. The Worker executes the turn asynchronously with the verified author’s current permissions, including for agent selection, delegation, and tool calls. The connector owns the address and delivery route.

The workflow must resolve the provider sender to an active verified Bifrost user. The workflow's identity must have the existing Run As grant when it submits for someone else. An external-only Halo contact without a verified Bifrost account stays on the existing Halo workflow.

## Submit an inbound message

Choose a stable subject when different audiences or kinds of work share an external ID. A connector can omit the subject when the external conversation ID already identifies the thread. A root message ID distinguishes threads within a shared container.

Use the provider's canonical action or message ID as `external_message_id`. An authorized replacement workflow using the same owner, selected organization and complete external address continues the same conversation. Retrying the same message and payload returns the original receipt. Reusing that message ID with a different payload returns a conflict. For deliberately separate conversations, give each an explicit address, for example a different subject or workflow-specific external conversation ID.

```python
from bifrost import AgentConversationAddress, agents

# These values come from the verified Halo action and trusted connector mapping.
halo_address = AgentConversationAddress(
    subject="ticket.private" if staff_only else "ticket.public",
    tenant_id=str(verified_halo_instance_id),
    external_conversation_id=str(verified_ticket_id),
)

receipt = await agents.receive(
    halo_address,
    str(verified_action_id),
    verified_bifrost_user_id,
    note_text,
    organization_id=selected_org_id,
    respondent_user_id=verified_technician_id,
    reply_workflow_id=halo_delivery_workflow_id,
    agent_name="Ticket Specialist",
)
```

```python
teams_address = AgentConversationAddress(
    subject="teams.channel" if verified_is_channel else "teams.dm",
    tenant_id=verified_entra_tenant_id,
    external_conversation_id=verified_channel_or_chat_id,
    root_message_id=verified_root_message_id if verified_is_channel else None,
)

receipt = await agents.receive(
    teams_address,
    verified_teams_message_id,
    verified_bifrost_user_id,
    message_text,
    organization_id=selected_org_id,
    reply_workflow_id=teams_delivery_workflow_id,
)
```

Use a stable Halo instance identifier as the external tenant ID for new Halo addresses. If an existing integration uses a Halo company identifier, preserve its address on upgrade. Changing that identifier also changes the thread.

Omit `agent_name` to use the default assistant with specialists available under the current organization and caller permissions. An explicit agent selects the specialist for that turn. The default respondent is the verified author. The designated respondent must also be an active verified user with reach into the selected organization.

A receipt means the Worker turn is durable. Additional messages on the same address are accepted and processed in admission order. Carry the return value for tracing. Connector workflows can finish once they have received it.

## Record a proactive message

Send the reminder through your existing provider connector. Once Teams confirms the
send, use the activity ID from that confirmation and the same address and execution
identity as the inbound DM workflow. An outbound message can start a thread.

```python
# confirmed_activity_id and delivered_text come from the connector's send receipt.
await agents.record_sent(
    address=teams_address,
    organization_id=selected_org_id,
    external_message_id=confirmed_activity_id,
    content=delivered_text,
)
```

This records what the recipient saw. It makes no provider call and starts no agent
run. On retry, replay the saved acknowledgement. If the provider may have accepted
the send but the workflow lost its acknowledgement, reconcile it with the provider
before sending again. A retry of the record call alone cannot duplicate the
provider message. Reusing the same activity ID with different text or in the
opposite direction returns HTTP 409. Filter the bot’s own activities at ingress.

A general question, an appointment reminder, and a later ticket notification can
share the same Teams DM. Use the Teams chat ID as their external conversation ID
and each activity's own ID as its external message ID. Include the ticket number
or appointment reference in the delivered text when the recipient needs it. A
reply in the DM continues there. A reply on the ticket uses the Halo address
and its public or private subject. Writing a Teams response back to Halo is a
separately authorized connector action.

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

The model’s own reply is already part of the conversation. Use the existing delivery receipt when sending it; reserve `record_sent` for outbound content the workflow originated.

For a question, store `result.input_request_id` alongside the outgoing provider message or action ID. The existing delivery receipt can hold this mapping. Use `result.respondent_user_id` to direct the question to the authorized respondent on a suitable surface.

## Verify a Teams DM through the connector

Use a designated internal DM and a user with access to a read-only specialist. From Teams, ask the specialist to read a known test record and report one field. Include a unique marker so the tester can find both sides of the exchange. For example, “Ask Work Tracking Agent to read the status of test ticket <ID> and reply with the status and marker <marker>. Leave the ticket unchanged.”

1. Capture the Teams activity ID. Check that intake recorded the verified human as the run user and returned the conversation ID. Replaying the same activity must return the original receipt.
2. Inspect the root run **and** the specialist run. Confirm the child completed a tool read and the returned field matches the test record. A completed root or a message explaining a failed child does not establish success.
3. Match the committed reply receipt to the delivery workflow and its provider acknowledgement. Read the resulting message back from the original DM. Replaying delivery must leave one reply.
4. Send a follow-up asking about the prior result. Verify the same conversation ID, a new activity ID, and a response consistent with the original record.

A Teams client or delegated MCP connection used as the tester must be able to send as that user and read the resulting DM. A Bifrost bot post exercises the outbound side only.

## Resume from a verified answer

Resolve a Teams `replyToId` against the outgoing question message ID. For Halo, resolve the answer's verified question or action reference against the outgoing question receipt. A ticket ID alone does not identify a question. If the provider supplies no explicit answer reference, the connector must establish the association before resuming.

```python
await agents.receive(
    original_address,
    verified_answer_message_id,
    verified_respondent_user_id,
    answer_text,
    organization_id=selected_org_id,
    input_request_id=question_delivery_receipt.input_request_id,
)
```

The accepted answer becomes evidence on the original conversation. The Worker retains the original author’s execution authority and agent and checks them again before continuing. Matching retries return the same receipt. The next attempt to answer a consumed request with a different message is declined.

## Existing conversations during upgrade

Ordinary intake matches the existing caller/owner, organization and external address. If earlier workflows forked that address, the next new message automatically continues the earliest-created thread. The conversation ID breaks timestamp ties. Changing the intake workflow leaves the choice stable.

An identical retry returns its original receipt and conversation, including on another historical fork. If both forks recorded that exact payload, the earliest matching thread supplies the receipt. Reusing the ID with a different payload from every recorded version returns HTTP 409. An answer carrying an outstanding request ID continues on the thread that asked the question. Existing transcripts, receipt links and completed provider effects stay in place.

Finish switching the intake writers together because older binaries still lock by workflow. The configured reply subscriber still needs current reach, and a resumed run keeps its original execution authority.

Remove the former `connection_id` argument from address constructors and delivery lookups when upgrading connector workflows. Historical threads and receipts retain their IDs. If two old connections under the same owner and organization used otherwise identical addresses, fresh intake returns 409 to prevent sharing their histories. Use distinct verified tenant or conversation IDs for those sources.

## Keep a ticket conversation without starting a second Worker

When the ticket dispatcher already owns a provider action, it can record the
verified author's message without delegating the dispatcher's permissions.
Select the organization from a trusted mapping. Load the exact Halo action and
verify its visibility, origin and author against the directory. Never infer
identity from an email header or an unverified webhook field.

```python
thread = AgentConversationAddress(
    tenant_id=halo_host,
    subject="ticket.private" if staff_only else "ticket.public",
    external_conversation_id=str(ticket_id),
)
receipt = await agents.receive(
    thread, str(action.id), verified_user_id, action.text,
    organization_id=organization_id, start_run=False,
)
# The existing ticket claim still controls who may act. After a successful
# provider write, use the confirmed action and its verified audience.
await agents.record_sent(
    thread, str(confirmed_action.id), confirmed_action.text,
    organization_id=organization_id,
)
```

A history-only receipt has no run, reply event, respondent or input request.
The connector needs AI execution permission in the selected scope in addition
to the normal author checks. Ordinary receive still starts a turn. It reads
previously recorded messages at that address. A separate autonomous enqueue
uses its own supplied input, so continue to read the authoritative ticket.
The addressed thread remains outside native Chat.

Replay the exact request after an uncertain response. Changing start_run for
the same message is a conflict. If a prior turn is queued or running, a new
history-only message returns 409 to avoid overtaking it. Retry after the
turn settles. Never replay a provider action just to repair its history.

## Shared-channel follow-up to verify separately

A first mention halfway through a Teams thread does not supply earlier messages
automatically. Before enabling catch-up, verify channel membership and the
permitted history for that audience. Test a first mention asking about the
preceding issue, a second participant with narrower permissions, a revoked
participant, an unrelated root, and retries. No earlier private tool result,
DM, or staff note may become channel context. Keep team-wide reads disabled
unless separately authorized.
