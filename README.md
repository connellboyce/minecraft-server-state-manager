# Minecraft Server State Manager

An AWS SAM application that starts, stops, and auto-shuts-down a Minecraft
server running on an EC2 instance, fronted by a JWT-authenticated API.

- `GET || PUT /api/v2/server` are exposed via an API
  Gateway HTTP API, protected by a native JWT authorizer.
- Beyond a valid token, the caller must have a **whitelisted profile** in the
  `minecraft-server-profiles` DynamoDB table, keyed by the token's `sub`
  claim. See [Authorizing users](#authorizing-users).
- The auto-shutdown watchdog is **not** publicly reachable — it's invoked
  directly by an EventBridge Scheduler schedule (IAM-authenticated, not
  HTTP), which polls the server every hour while it's running and stops it
  once no players are online.


## Prerequisites

- An EC2 instance running a Minecraft server, ideally with a fixed/known IP.
- `query.enabled=true` (and optionally a custom `query.port`) set in that
  server's `server.properties`.
- [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html)
  and the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html),
  both configured with credentials for the target AWS account.
- Python 3.13 (or `sam build --use-container` if you don't have a matching
  local interpreter — the `mcstatus` dependency is pure Python, so an exact
  version match isn't required for a successful build).
- An OAuth client registered with the authorization server
  (`https://auth.connellboyce.com`) capable of obtaining a token with scope
  `urn:cb:scope:minecraft:server:state#read` and/or
  `urn:cb:scope:minecraft:server:state#write`, with an audience matching one
  of `AudienceList` (default `mc-dash`, `mc-state-manager`).

## Deploy

```bash
sam build
sam deploy --guided
```

`sam deploy --guided` will prompt for a stack name, region, and the
parameters below, then save your answers to `samconfig.toml` for future
`sam deploy` runs.

### Parameters

`InstanceId`      EC2 instance ID of the Minecraft server       *(required)*
`ServerIp`        Public IP/DNS used to query server status     *(required)*
`QueryPort`       Minecraft query port                          `25565`
`ScheduleName`    Name of the EventBridge Scheduler schedule    `minecraft-uptime-check`
`OidcIssuer`      OAuth authorization server issuer URL         `https://auth.connellboyce.com`
`ReadScope`       Scope required for `GET /api/v2/server`       `urn:cb:scope:minecraft:server:state#read`
`WriteScope`      Scope required for `PUT /api/v2/server`       `urn:cb:scope:minecraft:server:state#write`
`AudienceList`    Allowed `aud` values                          `mc-dash,mc-state-manager`
`DiscordWebhookParam` SSM SecureString holding the Discord webhook URL `/minecraft-state-manager/discord-cb-alerts-webhook-url`

After deploying, the stack outputs `ApiEndpoint`, the base URL to call, and
`ProfilesTableName`.

## Authorizing users

A valid token alone isn't enough to call the server API. The caller's
`sub` claim must also match a profile in the `minecraft-server-profiles`
table with `whitelisted` set to `true`. Anyone else gets `403`.

The table starts empty, so **every request is rejected until you add a
profile**. For now, profiles are added by hand:

```bash
aws dynamodb put-item \
  --table-name minecraft-server-profiles \
  --item '{
    "sub":         {"S": "<sub claim from the user'\''s token>"},
    "mcUuid":      {"S": "<Minecraft account UUID>"},
    "mcUsername":  {"S": "<Minecraft username>"},
    "whitelisted": {"BOOL": true},
    "linkedAt":    {"S": "2026-12-04T00:00:00Z"}
  }'
```

`whitelisted` must be a DynamoDB `BOOL`. A string `"true"` is treated as
not whitelisted. To revoke access, set it to `false` or delete the item;
the check uses a strongly consistent read, so it takes effect on the next
request.

Only `sub` and `whitelisted` are used today. `mcUuid`, `mcUsername` and
`linkedAt` are stored for the account-linking APIs planned later.

The table has deletion protection and point-in-time recovery enabled, and
is retained if the stack is deleted. Because its name is fixed, deploying
the stack again after a delete fails until the retained table is removed
or imported.

All table access goes through the shared `profiles` package in
`layers/profiles/`, deployed as a Lambda layer. Functions call
`profiles.is_authorized(sub)` and never read the table directly.

## Calling the API

Both routes require `Authorization: Bearer <token>`, where the token is
issued by `OidcIssuer`, has an `aud` matching one of `AudienceList`, and
carries the scope required for that route. The token's `sub` must also
belong to a whitelisted profile (see [Authorizing users](#authorizing-users)),
or the request is rejected with `403`.

Both routes return the same payload shape, which deliberately keeps EC2's
lifecycle state and Minecraft's actual reachability as two independent
facts — one doesn't imply the other:

```json
{
  "minecraft": {
    "up": true,
    "players": 2
  },
  "ec2": {
    "status": "running",
    "instanceType": "t3.medium",
    "availabilityZone": "us-east-1a",
    "uptimeSeconds": 5423
  }
}
```

- `ec2.status` is the raw EC2 instance state (`pending`, `running`,
  `stopping`, `stopped`, etc.) — always accurate, never inferred.
- `minecraft.up` is only `true` once the Minecraft process itself responds to
  a status query — independent of whether EC2 is `running`. An EC2 instance
  can be `running` for a long time while `minecraft.up` stays `false` if the
  server process itself never comes up or crashes; that's a real, visible
  state now rather than being folded into one conflated status field.
  Minecraft is only ever queried when `ec2.status == "running"` (no point
  checking otherwise), so `minecraft.up` is always `false`/`players: 0` for
  any other EC2 state.
- `minecraft.players` is always an int (never `null`).
- `ec2.uptimeSeconds` is the time since the instance last started. It keeps
  counting while the instance is `stopping`, so a stop response shows how
  long that run lasted, and drops to `0` once the instance is `stopped`.


### `GET /api/v2/server`

Read-only status check. Requires `ReadScope`. No request body, no side
effects.


### `PUT /api/v2/server`

Sets the server's desired running state. Requires `WriteScope`.

Request body:
```json
{ "up": true }
```

Immediately after `PUT {"up": true}`, expect `ec2.status: "pending"` and
`minecraft.up: false` — starting the EC2 instance and the Minecraft process
both take time. Poll `GET` to watch `ec2.status` become `running` and then
`minecraft.up` become `true` once Minecraft finishes booting.

Returns `409` if `"up": true` is requested while the instance is still
`stopping` (retry shortly). Returns `400` if the body is missing or `up`
isn't a boolean.


## Discord alerts

When the server starts or stops, the function posts an embed to a Discord
webhook: "Your Minecraft Server is up!" or "Your Minecraft Server is
sleeping!", with who made the change and a timestamp. A user's change shows
their profile's `mcUsername` (falling back to the token's `username` claim,
then `sub`); the hourly auto-shutdown shows `AWS EventBridge`. Stop alerts
also show how long the server was up, as `Xh Ym Zs`.

Alerts are only sent for real transitions: starting a server that was
`stopped`, or stopping one that was `pending`/`running`. Changes made
outside this app (EC2 console, crashes) don't send alerts.

The webhook URL is a secret, so it lives in an SSM Parameter Store
`SecureString` (free standard tier, AWS managed `aws/ssm` key) that you
create once by hand. CloudFormation can't create `SecureString` parameters:

```bash
aws ssm put-parameter --region us-east-1 \
  --name /minecraft-state-manager/discord-cb-alerts-webhook-url \
  --type SecureString \
  --value 'https://discord.com/api/webhooks/...'
```

The function reads it on first use and caches it. Alerting is best-effort:
if the parameter or Discord is unavailable, the failure is logged as
`discord_alert_failed` and the start/stop request still succeeds.


## Operational note: redeploying and the schedule's toggle state

The app toggles the EventBridge schedule between `ENABLED`/`DISABLED` at
runtime (enabled while the server is up, disabled once it's stopped).
CloudFormation only re-issues an `UpdateSchedule` call when a `sam deploy`
actually changes a property on the `UptimeSchedule` resource in
`template.yaml` — and when it does, that call resends every property,
including the template's baseline `State: DISABLED`, which will silently
override whatever the app had toggled it to (even mid-session).

If you're deploying a change that touches the schedule resource, hit
`PUT {"up": false}` first (forces a known `DISABLED` baseline) and
`PUT {"up": true}` again afterward once the deploy completes. Deploys that
don't touch that resource block are unaffected.
