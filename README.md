# Minecraft Server State Manager

An AWS SAM application that starts, stops, and auto-shuts-down a Minecraft
server running on an EC2 instance, fronted by a JWT-authenticated API.

- `GET || PUT /api/v2/server` are exposed via an API
  Gateway HTTP API, protected by a native JWT authorizer.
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
`AppVersion`      Release version exposed via `/actuator/info`  `dev`

After deploying, the stack outputs `ApiEndpoint`, the base URL to call.

`AppVersion` is meant to be set by a CI job at deploy time
(`sam deploy --parameter-overrides AppVersion=<version> ...`, merged with
the rest of `parameter_overrides` in `samconfig.toml`), not edited by hand.

## Calling the API

Both routes require `Authorization: Bearer <token>`, where the token is
issued by `OidcIssuer`, has an `aud` matching one of `AudienceList`, and
carries the scope required for that route.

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
- `ec2.uptimeSeconds` reflects time since the instance's current `running`
  state began; `0` when not running.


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


### `GET /actuator/info`

Returns app name, version, and description. Requires a valid bearer token
(any audience/scope accepted by the authorizer — no specific scope
required), but is not scoped to `ReadScope`/`WriteScope`.

```json
{
  "app": {
    "name": "Minecraft Server State Manager",
    "version": "1.2.0",
    "description": "Starts, stops, and auto-shuts-down a Minecraft server running on an EC2 instance."
  }
}
```

`version` reflects whatever `AppVersion` was passed at the most recent
deploy (see Parameters above) — `"dev"` for manual/local deploys.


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
