# Reverse-split status connections

The SSI Execution tab reads the owner-only report from the private RS evidence bucket. NY4 sends masked observations to Box R once a minute during the exchange session. A report older than 120 seconds is shown with its observed time as an earlier observation. A missing report leaves the status unknown.

The NY4 local watchdog checks the live journal every ten seconds. If an owned order or position remains and the journal writer is gone, it records the fault and latches the RS entry stop. The unit has no IP access. The broker recovery approval is a separate guard. Client 140 remains reserved in the canonical registry. The pilot launcher requires broker recovery approval and the live arm in addition to its entry gates.

## Slack

Use the private [#reverse-split-pilot channel](https://app.slack.com/archives/C0CNR3AFN5T) in Magis Capital Partners. The publisher has an optional RS-specific incoming webhook and keeps its last acknowledged alert to suppress repeated messages. It posts changes such as armed, live order activity, recovery required, and broker-confirmed flat. The alert text carries status and directs the reader to SSI for order details.

The [Slack app manifest](reverse-split-slack-app.json) requests the `incoming-webhook` bot scope. Select the new channel during installation. Set `RS_PILOT_SLACK_WEBHOOK` in the Box R uploader's private `/etc/rs-pilot-telemetry/slack.env` after the app owner authorizes that channel. Leave the webhook URL in that file with root-only permissions. [Slack incoming webhooks](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/)

## Cursor and Grok

`pilot_status_reader.py` returns the redacted summary as JSON. The Cursor configuration on the user's PC starts the reader over MCP stdio and exposes one tool, `get_rs_pilot_status`. The key routes only to a Box R read-only role with a forced report command. The output includes the observation time, arm status at observation, feed freshness, recent candidate and verified evidence counts, watchdog state, and whether IBKR confirmed flat. It excludes the account, contract, ticket references, trades and credentials.

A separate Grok bot can call the same reader through a read-only function in its backend if it can run the command. Give that bot its own report-only key. A bot that already reads Slack can use the redacted alerts after it is given access to the private channel. Confirm the bot's deployment and supported transport before providing credentials. [MCP stdio transport](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)
