import json
import logging
import os
from datetime import datetime, timedelta, timezone

import boto3
from mcstatus import JavaServer

# Initialize AWS clients
ec2 = boto3.client('ec2')
scheduler = boto3.client('scheduler')

# Load environment variables
INSTANCE_ID = os.getenv("INSTANCE_ID")  # EC2 instance ID
RULE_NAME = os.getenv("RULE_NAME")  # EventBridge Scheduler schedule name
SERVER_IP = os.getenv("SERVER_IP")  # Minecraft server public IP or DNS
QUERY_PORT = int(os.getenv("QUERY_PORT", 25565))  # Default to 25565 if not set
APP_VERSION = os.getenv("APP_VERSION", "dev")  # Release version, set by CI at deploy time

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
    path = event.get("rawPath")

    _log(
        "invocation",
        trigger="http",
        method=method,
        path=path,
        sourceIp=http_context.get("sourceIp"),
        apiRequestId=request_context.get("requestId"),
        lambdaRequestId=context.aws_request_id,
        body=event.get("body") if method == "PUT" else None
    )

    if method == "GET" and path == "/actuator/info":
        return get_info()

    if method == "GET":
        return get_status()

    if method == "PUT":
        return set_server_state(event, schedule_target)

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
            "uptimeSeconds": _uptime_seconds(instance) if ec2_state == "running" else 0
        }
    }


def get_status():
    return _response(200, _status_payload(_describe_instance()))


def get_info():
    return _response(200, {
        "app": {
            "name": "Minecraft Server State Manager",
            "version": APP_VERSION,
            "description": "Starts, stops, and auto-shuts-down a Minecraft server running on an EC2 instance."
        }
    })


def set_server_state(event, schedule_target):
    try:
        payload = json.loads(event.get("body") or "{}")
        desired_up = payload["up"]
        if not isinstance(desired_up, bool):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return _response(400, {"error": "Body must be JSON with a boolean 'up' field."})

    if desired_up:
        return start_server(schedule_target)
    return stop_server(schedule_target)


def start_server(schedule_target):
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

    return _response(200, _status_payload(_describe_instance()))


def stop_server(schedule_target):
    instance = _describe_instance()
    _log("ec2_stop_instances", reason="explicit_stop_request", uptimeSeconds=_uptime_seconds(instance))
    ec2.stop_instances(InstanceIds=[INSTANCE_ID])

    _log("schedule_update", desiredState="DISABLED")
    scheduler.update_schedule(Name=RULE_NAME, State='DISABLED', FlexibleTimeWindow=flex_window, ScheduleExpression="rate(1 hour)", Target=schedule_target)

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

        return _response(200, _status_payload(_describe_instance()))

    _log("auto_shutdown_check", ec2State=ec2_state, players=players, decision="leave_running")
    return _response(200, _status_payload(instance, players=players))
