"""Setup through service APIs shared by both environments. Handles only disposable endpoints."""

import base64
import json
import re
import secrets
import time
import urllib.request


def require(test, reason):
    if not test:
        raise ValueError(reason)


def name(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][a-zA-Z0-9._-]{0,199}", value),
        "invalid disposable fixture name",
    )
    return value


def req(host, path, method="GET", body=None, auth=None, ctype="application/json"):
    headers = {"Content-Type": ctype}
    if auth:
        headers["Authorization"] = auth
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(
        urllib.request.Request("http://" + host + path, method=method, headers=headers, data=body),
        timeout=10,
    ) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def rabbit(host, username, password, queue, route, exchange):
    for value in (queue, route, exchange):
        name(value)
    auth = "Basic " + base64.b64encode((username + ":" + password).encode()).decode()

    def api(path, method="GET", doc=None):
        return req(host, "/api/" + path, method, doc, auth)

    path = "bindings/%2F/e/" + exchange + "/q/" + queue
    require(all(i["name"] != queue for i in api("queues/%2F")), "queue already exists")
    api("exchanges/%2F/" + exchange, "PUT", dict(type="direct", durable=True))
    api("queues/%2F/" + queue, "PUT", dict(durable=True, auto_delete=False))
    api(path, "POST", dict(routing_key=route, arguments={}))
    routes = api(path)
    require(
        len(routes) == 1
        and routes[0]["routing_key"] == route
        and routes[0]["destination"] == queue,
        "invalid RabbitMQ route",
    )
    q = api("queues/%2F/" + queue)
    require(
        q["name"] == queue and q.get("consumers", 0) == 0 and q.get("messages", 0) == 0,
        "queue in use",
    )
    user = api("permissions/%2F/" + username)
    require(
        re.match(user["read"], queue) and re.match(user["write"], exchange), "queue permissions"
    )
    return (
        "Created empty queue "
        + queue
        + ", checked "
        + exchange
        + " binding "
        + route
        + " and read/write permissions for "
        + username
    )


def influx(host, token, id, bucket, measurement, value):
    import math

    for field in (id, bucket, measurement):
        name(field)
    require(type(value) in (float, int) and math.isfinite(value), "expected finite sample")
    require(req(host, "/api/v2/setup")["allowed"], "InfluxDB already initialized")
    req(
        host,
        "/api/v2/setup",
        "POST",
        dict(
            username="admin", password=secrets.token_hex(18), org="dev", bucket=bucket, token=token
        ),
    )
    timestamp = time.time_ns()
    body = f"{measurement},correlationId={id} value={value} {timestamp}".encode()
    req(
        host,
        f"/api/v2/write?org=dev&bucket={bucket}&precision=ns",
        "POST",
        body,
        "Token " + token,
        "text/plain",
    )
    return f"dev/{bucket} initialized and {measurement}/{id} write acknowledged, Unix ns " + str(
        timestamp
    )


def mongo(host, id, collection):
    name(collection)
    from pymongo import MongoClient

    with MongoClient(
        "mongodb://" + host + "/?directConnection=true", serverSelectionTimeoutMS=10000
    ) as c:
        doc = {"correlationId": name(id)}
        oid = c.app[collection].insert_one(doc).inserted_id
        require(c.app[collection].find_one(doc)["_id"] == oid, "unexpected document")
        return f"app.{collection} inserted and read {id}, object " + str(oid)


def realm(secret):
    return {
        "realm": "dev",
        "enabled": True,
        "sslRequired": "none",
        "clients": [
            dict(
                clientId="spex",
                enabled=True,
                publicClient=False,
                secret=secret,
                standardFlowEnabled=False,
                clientAuthenticatorType="client-secret",
                serviceAccountsEnabled=True,
                protocol="openid-connect",
            )
        ],
    }


def tokencheck(host, secret):
    import urllib.parse

    form = urllib.parse.urlencode(
        dict(
            client_id="spex", client_secret=secret, grant_type="client_credentials", scope="openid"
        )
    ).encode()
    got = req(
        host,
        "/realms/dev/protocol/openid-connect/token",
        "POST",
        form,
        ctype="application/x-www-form-urlencoded",
    )
    require(
        got.get("access_token") and got.get("token_type", "").lower() == "bearer",
        "no client-credentials token",
    )
    return "Keycloak realm dev returned bearer token for spex via client_credentials"
