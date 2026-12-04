import json
import logging
import os
import re

import boto3

from rcon import RconClient, RconError

ec2 = boto3.client('ec2')
ssm = boto3.client('ssm')
secretsmanager = boto3.client('secretsmanager')

INSTANCE_ID = os.getenv("INSTANCE_ID")  # EC2 instance ID
SERVER_IP = os.getenv("SERVER_IP")  # Minecraft server public IP or DNS
RCON_PORT = int(os.getenv("RCON_PORT", 25575))
RCON_SECRET_ARN = os.getenv("RCON_SECRET_ARN")  # Secrets Manager secret holding rcon.password
SERVER_DIR = os.getenv("SERVER_DIR")  # Absolute path to the server's working directory on the instance

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")  # valid Minecraft username charset

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_rcon_password_cache = None


def _log(event_name, **fields):
    logger.info(json.dumps({"event": event_name, **fields}, default=str))


def _response(status_code, body_dict):
    _log("response", statusCode=status_code, body=body_dict)
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body_dict)
    }


def lambda_handler(event, context):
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
        body=event.get("body") if method in ("PUT", "DELETE") else None
    )

    if not _instance_running():
        return _response(503, {"error": "Server is not running."})

    try:
        if path == "/api/v1/whitelist" and method == "GET":
            return get_whitelist()
        if path == "/api/v1/whitelist" and method == "PUT":
            return add_to_whitelist(event)
        if path == "/api/v1/whitelist" and method == "DELETE":
            return remove_from_whitelist(event)
        if path == "/api/v1/ops" and method == "GET":
            return get_ops()
    except RconError as e:
        _log("rcon_error", error=str(e))
        return _response(502, {"error": f"RCON error: {e}"})
    except _RemoteFileError as e:
        _log("remote_file_error", error=str(e))
        return _response(502, {"error": str(e)})

    return _response(400, {"error": "Unsupported route."})


def _instance_running():
    response = ec2.describe_instances(InstanceIds=[INSTANCE_ID])
    instance = response['Reservations'][0]['Instances'][0]
    return instance['State']['Name'] == "running"


def get_whitelist():
    entries = _read_remote_json("whitelist.json")
    return _response(200, {"whitelist": entries})


def get_ops():
    entries = _read_remote_json("ops.json")
    return _response(200, {"ops": entries})


def add_to_whitelist(event):
    username = _parse_username(event)
    if username is None:
        return _response(400, {"error": "Body must be JSON with a 'username' field (valid Minecraft username)."})

    with RconClient(SERVER_IP, RCON_PORT, _rcon_password()) as rcon:
        result = rcon.command(f"whitelist add {username}")
    _log("whitelist_add", username=username, rconResult=result)
    return _response(200, {"result": result})


def remove_from_whitelist(event):
    username = _parse_username(event)
    if username is None:
        return _response(400, {"error": "Body must be JSON with a 'username' field (valid Minecraft username)."})

    with RconClient(SERVER_IP, RCON_PORT, _rcon_password()) as rcon:
        result = rcon.command(f"whitelist remove {username}")
    _log("whitelist_remove", username=username, rconResult=result)
    return _response(200, {"result": result})


def _parse_username(event):
    try:
        payload = json.loads(event.get("body") or "{}")
        username = payload["username"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(username, str) or not _USERNAME_RE.match(username):
        return None
    return username


def _rcon_password():
    global _rcon_password_cache
    if _rcon_password_cache is None:
        _rcon_password_cache = secretsmanager.get_secret_value(SecretId=RCON_SECRET_ARN)['SecretString']
    return _rcon_password_cache


class _RemoteFileError(Exception):
    pass


def _read_remote_json(filename):
    """Reads and parses a JSON file from the instance's server directory via SSM Run Command."""
    command_id = ssm.send_command(
        InstanceIds=[INSTANCE_ID],
        DocumentName="AWS-RunShellScript",
        Parameters={"commands": [f"cat {SERVER_DIR}/{filename}"]},
        TimeoutSeconds=30,
    )['Command']['CommandId']

    waiter = ssm.get_waiter('command_executed')
    try:
        waiter.wait(
            CommandId=command_id,
            InstanceId=INSTANCE_ID,
            WaiterConfig={"Delay": 1, "MaxAttempts": 20}
        )
    except Exception:
        pass  # fall through — get_command_invocation below reports the real status/error

    invocation = ssm.get_command_invocation(CommandId=command_id, InstanceId=INSTANCE_ID)
    if invocation['Status'] != 'Success':
        raise _RemoteFileError(
            f"Failed to read {filename} from the instance: "
            f"{invocation.get('StandardErrorContent') or invocation['Status']}"
        )

    try:
        return json.loads(invocation['StandardOutputContent'])
    except ValueError as e:
        raise _RemoteFileError(f"{filename} on the instance is not valid JSON: {e}") from e
