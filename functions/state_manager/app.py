import json
import logging
import os
from datetime import datetime, timedelta, timezone

import boto3
from mcstatus import JavaServer
from profiles import authorize

import discord_alerts

# Initialize AWS clients
ec2 = boto3.client('ec2')
scheduler = boto3.client('scheduler')

# Load environment variables
INSTANCE_ID = os.getenv("INSTANCE_ID")  # EC2 instance ID
RULE_NAME = os.getenv("RULE_NAME")  # EventBridge Scheduler schedule name
SERVER_IP = os.getenv("SERVER_IP")  # Minecraft server public IP or DNS
QUERY_PORT = int(os.getenv("QUERY_PORT", 25565))  # Default to 25565 if not set

flex_window = { "Mode": "OFF" }

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def _log(event_name, **fields):
    logger.info(json.dumps({"event": event_name, **fields}, default=str))


def lambda_handler(event, context):
    schedule_target = {
        "RoleArn": os.getenv("SCHEDULE_ROLE"),
        "Arn": context.invoked_function_arn,
        "Input": json.dumps({"action": "auto-shutdown-check"})
    }

    if event.get("action") == "auto-shutdown-check":
        _log("invocation", trigger="direct-invoke", action="auto-shutdown-check", lambdaRequestId=context.aws_request_id)
        return auto_shutdown_check(schedule_target)

    request_context = event.get("requestContext", {})
    http_context = request_context.get("http", {})
    method = http_context.get("method")

    _log(
        "invocation",
        trigger="http",
        method=method,
        path=event.get("rawPath"),
        sourceIp=http_context.get("sourceIp"),
        apiRequestId=request_context.get("requestId"),
        lambdaRequestId=context.aws_request_id,
        body=event.get("body") if method == "PUT" else None
    )

    claims = request_context.get("authorizer", {}).get("jwt", {}).get("claims", {})
    sub = claims.get("sub")
    profile = authorize(sub)
    if profile is None:
        _log("authorization_denied", sub=sub)
        return _response(403, {"error": "Your account is not authorized to manage this server."})

    # Name shown in alerts: the linked Minecraft username, falling back to the
    # login username from the token, then the sub itself.
    actor = profile.mc_username or claims.get("username") or sub

    if method == "GET":
        return get_status()

    if method == "PUT":
        return set_server_state(event, schedule_target, actor)

    return _response(400, {"error": "Unsupported method."})


def _response(status_code, body_dict):
    _log("response", statusCode=status_code, body=body_dict)
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body_dict)
    }


def _describe_instance():
    response = ec2.describe_instances(InstanceIds=[INSTANCE_ID])
    return response['Reservations'][0]['Instances'][0]


def _query_players():
    """Returns the online player count as an int, or None if the server is unreachable."""
    try:
        server = JavaServer(SERVER_IP, QUERY_PORT)
        status = server.status()
        return int(status.players.online or 0)
    except Exception as e:
        _log("mcstatus_query_failed", serverIp=SERVER_IP, serverPort=QUERY_PORT, error=f"{type(e).__name__}: {e}")
        return None


def _uptime_seconds(instance):
    launch_time = instance.get("LaunchTime")
    if launch_time is None:
        return 0
    return int((datetime.now(timezone.utc) - launch_time).total_seconds())


_UNSET = object()

_UP_STATES = ("pending", "running", "stopping")


def _status_payload(instance, players=_UNSET):
    # EC2 lifecycle and Minecraft reachability are independent facts about the world —
    # only skip querying mcstatus (not skip *reporting*) when EC2 isn't running, since
    # Minecraft can't possibly be up if the instance itself isn't.
    ec2_state = instance['State']['Name']
    if players is _UNSET:
        players = _query_players() if ec2_state == "running" else None

    return {
        "minecraft": {
            "up": players is not None,
            "players": players if players is not None else 0
        },
        "ec2": {
            "status": ec2_state,
            "instanceType": instance.get("InstanceType"),
            "availabilityZone": instance.get("Placement", {}).get("AvailabilityZone"),
            # LaunchTime is kept after a stop, so only report uptime until the
            # instance is fully down. While `stopping` it's the length of the
            # run being ended.
            "uptimeSeconds": _uptime_seconds(instance) if ec2_state in _UP_STATES else 0
        }
    }


def get_status():
    return _response(200, _status_payload(_describe_instance()))


def set_server_state(event, schedule_target, actor):
    try:
        payload = json.loads(event.get("body") or "{}")
        desired_up = payload["up"]
        if not isinstance(desired_up, bool):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return _response(400, {"error": "Body must be JSON with a boolean 'up' field."})

    if desired_up:
        return start_server(schedule_target, actor)
    return stop_server(schedule_target, actor)


def start_server(schedule_target, actor):
    instance = _describe_instance()
    state = instance['State']['Name']

    if state == "stopping":
        _log("start_rejected", reason="instance_stopping")
        return _response(409, {"error": "Server is in the process of shutting down. Try again in a few moments."})

    _log("ec2_start_instances", priorState=state)
    ec2.start_instances(InstanceIds=[INSTANCE_ID])

    start_date = datetime.now(timezone.utc) + timedelta(hours=1)
    _log("schedule_update", desiredState="ENABLED", startDate=start_date)
    scheduler.update_schedule(Name=RULE_NAME, State='ENABLED', FlexibleTimeWindow=flex_window, ScheduleExpression="rate(1 hour)", StartDate=start_date, Target=schedule_target)

    # Only alert on a real transition, not a start request for a server that's already up.
    if state == "stopped":
        discord_alerts.notify_started(actor)

    return _response(200, _status_payload(_describe_instance()))


def stop_server(schedule_target, actor):
    instance = _describe_instance()
    state = instance['State']['Name']
    uptime = _uptime_seconds(instance)
    _log("ec2_stop_instances", reason="explicit_stop_request", uptimeSeconds=uptime)
    ec2.stop_instances(InstanceIds=[INSTANCE_ID])

    _log("schedule_update", desiredState="DISABLED")
    scheduler.update_schedule(Name=RULE_NAME, State='DISABLED', FlexibleTimeWindow=flex_window, ScheduleExpression="rate(1 hour)", Target=schedule_target)

    # Only alert on a real transition, not a stop request for a server that's already down.
    if state in ("pending", "running"):
        discord_alerts.notify_stopped(actor, uptime)

    return _response(200, _status_payload(_describe_instance()))


def auto_shutdown_check(schedule_target):
    instance = _describe_instance()
    ec2_state = instance['State']['Name']

    if ec2_state != "running":
        _log("auto_shutdown_check", ec2State=ec2_state, decision="disable_schedule_not_running")
        scheduler.update_schedule(Name=RULE_NAME, State='DISABLED', FlexibleTimeWindow=flex_window, ScheduleExpression="rate(1 hour)", Target=schedule_target)
        return _response(200, _status_payload(instance))

    players = _query_players()

    if players is None or players == 0:
        reason = "no_players_online" if players == 0 else "unreachable"
        uptime = _uptime_seconds(instance)
        _log("auto_shutdown_check", ec2State=ec2_state, players=players, decision="stop", reason=reason, uptimeSeconds=uptime)
        _log("ec2_stop_instances", reason=reason, uptimeSeconds=uptime)
        ec2.stop_instances(InstanceIds=[INSTANCE_ID])

        # Disable EventBridge schedule
        _log("schedule_update", desiredState="DISABLED")
        scheduler.update_schedule(Name=RULE_NAME, State='DISABLED', FlexibleTimeWindow=flex_window, ScheduleExpression="rate(1 hour)", Target=schedule_target)

        discord_alerts.notify_stopped(discord_alerts.AUTOMATION_ACTOR, uptime)

        return _response(200, _status_payload(_describe_instance()))

    _log("auto_shutdown_check", ec2State=ec2_state, players=players, decision="leave_running")
    return _response(200, _status_payload(instance, players=players))
