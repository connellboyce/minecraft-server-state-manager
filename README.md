# Minecraft Server State Manager

An AWS SAM application that starts, stops, and auto-shuts-down a Minecraft
server running on an EC2 instance.

- `/start` and `/stop` are exposed via a Lambda Function URL.
- `/manage-state` is invoked directly by an
  EventBridge Scheduler schedule (IAM-authenticated, not HTTP), which polls
  the server every hour while it's running and stops it once no players are
  online.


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

## Deploy

```bash
sam build
sam deploy --guided
```

`sam deploy --guided` will prompt for a stack name, region, and the
parameters below, then save your answers to `samconfig.toml` for future
`sam deploy` runs.

### Parameters

`InstanceId`   EC2 instance ID of the Minecraft server     *(required)* 
`ServerIp`     Public IP/DNS used to query server status   *(required)*
`QueryPort`    Minecraft query port                        `25565`
`ScheduleName` Name of the EventBridge Scheduler schedule  `minecraft-uptime-check`

After deploying, the stack outputs the Function URL to call for `/start` and
`/stop`.


## Operational note: redeploying and the schedule's toggle state

The app toggles the EventBridge schedule between `ENABLED`/`DISABLED` at
runtime (enabled while the server is up, disabled once it's stopped).
CloudFormation only re-issues an `UpdateSchedule` call when a `sam deploy`
actually changes a property on the `UptimeSchedule` resource in
`template.yaml` — and when it does, that call resends every property,
including the template's baseline `State: DISABLED`, which will silently
override whatever the app had toggled it to (even mid-session).

If you're deploying a change that touches the schedule resource, hit `/stop`
first (forces a known `DISABLED` baseline) and `/start` again afterward once
the deploy completes. Deploys that don't touch that resource block are
unaffected.
