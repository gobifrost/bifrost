# Route Halo and Teams messages into agent conversations

Keep provider verification, tenant lookup, and delivery in the existing connector workflows. After verification, use `agents.receive()` to start or continue a Bifrost conversation. Pass the selected Bifrost organization from trusted connector configuration or routing. An external company or tenant ID is part of the address and carries no authority to select a Bifrost organization.

The workflow must resolve the provider sender to an active verified Bifrost user. The workflow's identity must have the existing Run As grant when it submits for someone else. An external-only Halo contact without a verified Bifrost account stays on the existing Halo workflow.

## Submit an inbound message

Choose a stable subject when different audiences or kinds of work share an external ID. A connector can omit the subject when the external conversation ID already identifies the thread. A root message ID distinguishes threads within a shared container.

Use the provider's canonical action or message ID as `external_message_id`. An authorized replacement workflow using the same owner, selected organization and complete external address continues the same conversation. Retrying the same message and payload returns the original receipt. Reusing that message ID with a different payload returns a conflict. For deliberately separate conversations, give each an explicit address, for example a different subject or workflow-specific external conversation ID.

```python
from bifrost import AgentConversationAddress, agents

# These values come from the verified Halo action and trusted connector mapping.
halo_address = AgentConversationAddress(
    subject="ticket.private" if staff_only else "ticket.public",
    connection_id=halo_connection_id,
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
    connection_id=teams_connection_id,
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

Use a stable instance identifier for new Halo addresses. If an existing integration uses a Halo company identifier, preserve its address on upgrade. Changing that identifier also changes the thread.

Omit `agent_name` to use the default assistant with specialists available under the current organization and caller permissions. An explicit agent selects the specialist for that turn. The default respondent is the verified author. The designated respondent must also be an active verified user with reach into the selected organization.

A receipt means the Worker turn is durable. Additional messages on the same address are accepted and processed in admission order. Carry the return value for tracing. Connector workflows can finish once they have received it.

## Read the committed result and own delivery

Subscribe the configured delivery workflow to `agents.reply` and `agents.input_requested`. Both events contain a receipt ID. Workflow subscribers read it from `_event["body"]`. In the Events REST API, the same payload is under the event record's `data` field.

```python
from bifrost import agents, workflow

@workflow(name="deliver_teams_agent_reply")
async def deliver_teams_agent_reply(_event: dict) -> None:
    receipt_id = _event["body"]["receipt_id"]
    result = await agents.get_addressed_result(receipt_id)
    # Look up the activity in the Teams connector's verified ingress records.
    inbound = await read_verified_teams_ingress(
        connection_id=result.address.connection_id,
        tenant_id=result.address.tenant_id,
        conversation_id=result.address.external_conversation_id,
        activity_id=result.external_message_id,
    )
    await send_with_existing_teams_delivery(
        service_url=inbound.service_url,
        activity_id=inbound.activity_id,
        content=result.question or result.reply,
        respondent_user_id=result.respondent_user_id,
        idempotency_key=receipt_id,
        input_request_id=result.input_request_id,
    )
```

Use the verified ingress record for the Teams `serviceUrl` and activity ID. Multiple activities share the same durable conversation address. The authorized result identifies the activity for this turn, so the delivery workflow can recover its destination directly.

Keep one outgoing effect owner per provider and audience. Before sending, verify that the address resolves to the expected connection, tenant and audience. Record the provider's send acknowledgement using the receipt ID. `agents.reply` means the reply is ready for delivery. The provider acknowledgement confirms whether it was sent.

For a question, store `result.input_request_id` alongside the outgoing provider message or action ID. The existing delivery receipt can hold this mapping. Use `result.respondent_user_id` to direct the question to the authorized respondent on a suitable surface.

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

The accepted answer becomes evidence on the original conversation. The Worker retains the original execution identity, agent, and workflow permission source and checks them again before continuing. Matching retries return the same receipt. The next attempt to answer a consumed request with a different message is declined.

## Existing conversations during upgrade

Ordinary intake matches the existing caller/owner, organization and external address. If earlier workflows forked that address, the next new message automatically continues the earliest-created thread. The conversation ID breaks timestamp ties. Changing the intake workflow leaves the choice stable.

An identical retry returns its original receipt and conversation, including on another historical fork. If both forks recorded that exact payload, the earliest matching thread supplies the receipt. Reusing the ID with a different payload from every recorded version returns HTTP 409. An answer carrying an outstanding request ID continues on the thread that asked the question. Existing transcripts, receipt links and completed provider effects stay in place.

Finish switching the intake writers together because older binaries still lock by workflow. The SDK call stays the same. The configured reply subscriber still needs current reach, and a resumed run keeps its original execution authority.
