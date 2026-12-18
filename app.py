"""SkyDine Flask REST API backed by Amazon DynamoDB, Amazon SNS, and JWT RBAC."""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any

import boto3
import jwt
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from dotenv import load_dotenv
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

ROOT_ENV = Path(__file__).resolve().parent.parent / ".env"
if ROOT_ENV.exists():
    load_dotenv(ROOT_ENV)

PLACEHOLDER_JWT_SECRET = "replace-with-a-64-char-random-secret"
DEV_FALLBACK_JWT_SECRET = "skydine-local-dev-secret-change-before-production"

VALID_ROLES = {"customer", "restaurant", "delivery"}
ORDER_STATUSES = [
    "PLACED",
    "CONFIRMED",
    "PREPARING",
    "READY_FOR_PICKUP",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
]

ROLE_TRANSITIONS: dict[str, dict[str, set[str]]] = {
    "customer": {
        "PLACED": {"CANCELLED"},
    },
    "restaurant": {
        "PLACED": {"CONFIRMED", "CANCELLED"},
        "CONFIRMED": {"PREPARING"},
        "PREPARING": {"READY_FOR_PICKUP"},
    },
    "delivery": {
        "READY_FOR_PICKUP": {"OUT_FOR_DELIVERY"},
        "OUT_FOR_DELIVERY": {"DELIVERED"},
    },
}


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def to_dynamodb(value: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB serialization."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(round(value, 4)))
    if isinstance(value, dict):
        return {k: to_dynamodb(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [to_dynamodb(item) for item in value]
    return value


def from_dynamodb(value: Any) -> Any:
    """Recursively convert DynamoDB Decimal instances into int or float."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: from_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamodb(item) for item in value]
    return value


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    """Return a sanitized user payload without password hashes."""
    return {
        "user_id": user["user_id"],
        "name": user["name"],
        "email": user["email"],
        "role": user["role"],
        "phone": user.get("phone", ""),
        "address": user.get("address", ""),
        "created_at": user.get("created_at", ""),
    }


def resolve_jwt_secret(flask_env: str) -> str:
    """Return the JWT secret or fail fast if production uses a missing/placeholder key."""
    secret = os.getenv("JWT_SECRET_KEY", "").strip()
    if flask_env == "production":
        if not secret or secret == PLACEHOLDER_JWT_SECRET or len(secret) < 16:
            raise RuntimeError(
                "JWT_SECRET_KEY environment variable must be set to a unique secret "
                "(at least 16 chars) when FLASK_ENV=production."
            )
        return secret
    if not secret or secret == PLACEHOLDER_JWT_SECRET:
        return DEV_FALLBACK_JWT_SECRET
    return secret


class ConflictError(Exception):
    """Raised when an operation conflicts with current resource state."""


class DynamoRepository:
    """Data access layer backed by Amazon DynamoDB and Amazon SNS."""

    def __init__(self, region: str, table_names: dict[str, str], sns_topic_arn: str) -> None:
        self.region = region
        self.table_names = table_names
        self.sns_topic_arn = sns_topic_arn
        self._ddb_resource = boto3.resource("dynamodb", region_name=region)
        self._ddb_client = boto3.client("dynamodb", region_name=region)
        self._sns_client = boto3.client("sns", region_name=region)

        self.users = self._ddb_resource.Table(table_names["users"])
        self.restaurants = self._ddb_resource.Table(table_names["restaurants"])
        self.menu = self._ddb_resource.Table(table_names["menu"])
        self.orders = self._ddb_resource.Table(table_names["orders"])

    def check_aws_health(self) -> dict[str, Any]:
        """Verify AWS credentials, all 4 DynamoDB tables, and optional SNS topic."""
        tables_status = {}
        for key, table_name in self.table_names.items():
            resp = self._ddb_client.describe_table(TableName=table_name)
            tables_status[key] = {
                "table_name": table_name,
                "status": resp["Table"]["TableStatus"],
            }

        sns_status = "skipped"
        if self.sns_topic_arn and "123456789012" not in self.sns_topic_arn:
            self._sns_client.get_topic_attributes(TopicArn=self.sns_topic_arn)
            sns_status = "ready"

        return {
            "status": "ok",
            "region": self.region,
            "tables": tables_status,
            "sns": sns_status,
        }

    # --- Users ---
    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        resp = self.users.query(
            IndexName="email-index",
            KeyConditionExpression=Key("email").eq(email),
            Limit=1,
        )
        items = resp.get("Items", [])
        return from_dynamodb(items[0]) if items else None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        resp = self.users.get_item(Key={"user_id": user_id})
        item = resp.get("Item")
        return from_dynamodb(item) if item else None

    def create_user(self, user: dict[str, Any]) -> dict[str, Any]:
        self.users.put_item(
            Item=to_dynamodb(user),
            ConditionExpression="attribute_not_exists(user_id)",
        )
        return user

    def update_user_cart(self, user_id: str, cart: dict[str, Any]) -> dict[str, Any]:
        resp = self.users.update_item(
            Key={"user_id": user_id},
            UpdateExpression="SET cart = :cart, updated_at = :updated_at",
            ExpressionAttributeValues=to_dynamodb(
                {":cart": cart, ":updated_at": utc_now_iso()}
            ),
            ReturnValues="ALL_NEW",
        )
        return from_dynamodb(resp["Attributes"]).get("cart", {})

    # --- Restaurants ---
    def list_restaurants(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        resp = self.restaurants.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = self.restaurants.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [from_dynamodb(item) for item in items]

    def get_restaurant(self, restaurant_id: str) -> dict[str, Any] | None:
        resp = self.restaurants.get_item(Key={"restaurant_id": restaurant_id})
        item = resp.get("Item")
        return from_dynamodb(item) if item else None

    def get_restaurants_by_owner(self, owner_id: str) -> list[dict[str, Any]]:
        resp = self.restaurants.query(
            IndexName="owner_id-index",
            KeyConditionExpression=Key("owner_id").eq(owner_id),
        )
        return [from_dynamodb(item) for item in resp.get("Items", [])]

    def create_restaurant(self, restaurant: dict[str, Any]) -> dict[str, Any]:
        self.restaurants.put_item(Item=to_dynamodb(restaurant))
        return restaurant

    def update_restaurant(self, restaurant_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        updates = {**fields, "updated_at": utc_now_iso()}
        expr_parts = []
        expr_names: dict[str, str] = {}
        expr_values: dict[str, Any] = {}
        for idx, (key, val) in enumerate(updates.items()):
            name_ph = f"#k{idx}"
            val_ph = f":v{idx}"
            expr_parts.append(f"{name_ph} = {val_ph}")
            expr_names[name_ph] = key
            expr_values[val_ph] = to_dynamodb(val)

        resp = self.restaurants.update_item(
            Key={"restaurant_id": restaurant_id},
            UpdateExpression="SET " + ", ".join(expr_parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            ReturnValues="ALL_NEW",
        )
        return from_dynamodb(resp["Attributes"])

    # --- Menu ---
    def list_menu_items(self, restaurant_id: str) -> list[dict[str, Any]]:
        resp = self.menu.query(
            IndexName="restaurant_id-index",
            KeyConditionExpression=Key("restaurant_id").eq(restaurant_id),
        )
        return [from_dynamodb(item) for item in resp.get("Items", [])]

    def get_menu_item(self, item_id: str) -> dict[str, Any] | None:
        resp = self.menu.get_item(Key={"item_id": item_id})
        item = resp.get("Item")
        return from_dynamodb(item) if item else None

    def create_menu_item(self, item: dict[str, Any]) -> dict[str, Any]:
        self.menu.put_item(Item=to_dynamodb(item))
        return item

    def update_menu_item(self, item_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        updates = {**fields, "updated_at": utc_now_iso()}
        expr_parts = []
        expr_names: dict[str, str] = {}
        expr_values: dict[str, Any] = {}
        for idx, (key, val) in enumerate(updates.items()):
            name_ph = f"#k{idx}"
            val_ph = f":v{idx}"
            expr_parts.append(f"{name_ph} = {val_ph}")
            expr_names[name_ph] = key
            expr_values[val_ph] = to_dynamodb(val)

        resp = self.menu.update_item(
            Key={"item_id": item_id},
            UpdateExpression="SET " + ", ".join(expr_parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            ReturnValues="ALL_NEW",
        )
        return from_dynamodb(resp["Attributes"])

    def delete_menu_item(self, item_id: str) -> None:
        self.menu.delete_item(Key={"item_id": item_id})

    # --- Orders ---
    def create_order(self, order: dict[str, Any]) -> dict[str, Any]:
        self.orders.put_item(Item=to_dynamodb(order))
        return order

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        resp = self.orders.get_item(Key={"order_id": order_id})
        item = resp.get("Item")
        return from_dynamodb(item) if item else None

    def list_orders_by_customer(self, customer_id: str) -> list[dict[str, Any]]:
        resp = self.orders.query(
            IndexName="customer_id-index",
            KeyConditionExpression=Key("customer_id").eq(customer_id),
        )
        return [from_dynamodb(item) for item in resp.get("Items", [])]

    def list_orders_by_restaurant(self, restaurant_id: str) -> list[dict[str, Any]]:
        resp = self.orders.query(
            IndexName="restaurant_id-index",
            KeyConditionExpression=Key("restaurant_id").eq(restaurant_id),
        )
        return [from_dynamodb(item) for item in resp.get("Items", [])]

    def list_orders_by_status(self, status: str) -> list[dict[str, Any]]:
        resp = self.orders.query(
            IndexName="status-index",
            KeyConditionExpression=Key("status").eq(status),
        )
        return [from_dynamodb(item) for item in resp.get("Items", [])]

    def list_orders_by_delivery_partner(self, delivery_partner_id: str) -> list[dict[str, Any]]:
        resp = self.orders.query(
            IndexName="delivery_partner_id-index",
            KeyConditionExpression=Key("delivery_partner_id").eq(delivery_partner_id),
        )
        return [from_dynamodb(item) for item in resp.get("Items", [])]

    def update_order_status(
        self,
        order_id: str,
        expected_status: str,
        new_status: str,
        extra_fields: dict[str, Any] | None = None,
        claim_delivery_partner_id: str | None = None,
    ) -> dict[str, Any]:
        updates = {"status": new_status, "updated_at": utc_now_iso(), **(extra_fields or {})}
        expr_parts = []
        expr_names: dict[str, str] = {}
        expr_values: dict[str, Any] = {}

        for idx, (key, val) in enumerate(updates.items()):
            name_ph = f"#k{idx}"
            val_ph = f":v{idx}"
            expr_parts.append(f"{name_ph} = {val_ph}")
            expr_names[name_ph] = key
            expr_values[val_ph] = to_dynamodb(val)

        condition = Attr("status").eq(expected_status)
        if claim_delivery_partner_id:
            condition = condition & (
                Attr("delivery_partner_id").not_exists() | Attr("delivery_partner_id").eq("")
            )

        try:
            resp = self.orders.update_item(
                Key={"order_id": order_id},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ConditionExpression=condition,
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ReturnValues="ALL_NEW",
            )
            return from_dynamodb(resp["Attributes"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConflictError("Order state changed concurrently; please refresh.") from exc
            raise

    def publish_order_event(self, subject: str, payload: dict[str, Any]) -> None:
        """Publish an order lifecycle notification to SNS when configured."""
        if not self.sns_topic_arn or "123456789012" in self.sns_topic_arn:
            return
        self._sns_client.publish(
            TopicArn=self.sns_topic_arn,
            Subject=subject[:100],
            Message=str(payload),
        )


class InMemoryRepository:
    """Thread-unsafe local in-memory store for unit tests and offline dev."""

    def __init__(self, region: str = "us-east-1", table_names: dict[str, str] | None = None) -> None:
        self.region = region
        self.table_names = table_names or {}
        self.users: dict[str, dict[str, Any]] = {}
        self.restaurants: dict[str, dict[str, Any]] = {}
        self.menu: dict[str, dict[str, Any]] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.published_events: list[tuple[str, dict[str, Any]]] = []

    def check_aws_health(self) -> dict[str, Any]:
        raise NoCredentialsError()

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        for user in self.users.values():
            if user["email"] == email:
                return dict(user)
        return None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        user = self.users.get(user_id)
        return dict(user) if user else None

    def create_user(self, user: dict[str, Any]) -> dict[str, Any]:
        self.users[user["user_id"]] = dict(user)
        return dict(user)

    def update_user_cart(self, user_id: str, cart: dict[str, Any]) -> dict[str, Any]:
        self.users[user_id]["cart"] = cart
        self.users[user_id]["updated_at"] = utc_now_iso()
        return cart

    def list_restaurants(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.restaurants.values()]

    def get_restaurant(self, restaurant_id: str) -> dict[str, Any] | None:
        r = self.restaurants.get(restaurant_id)
        return dict(r) if r else None

    def get_restaurants_by_owner(self, owner_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.restaurants.values() if r.get("owner_id") == owner_id]

    def create_restaurant(self, restaurant: dict[str, Any]) -> dict[str, Any]:
        self.restaurants[restaurant["restaurant_id"]] = dict(restaurant)
        return dict(restaurant)

    def update_restaurant(self, restaurant_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        self.restaurants[restaurant_id].update({**fields, "updated_at": utc_now_iso()})
        return dict(self.restaurants[restaurant_id])

    def list_menu_items(self, restaurant_id: str) -> list[dict[str, Any]]:
        return [dict(m) for m in self.menu.values() if m.get("restaurant_id") == restaurant_id]

    def get_menu_item(self, item_id: str) -> dict[str, Any] | None:
        m = self.menu.get(item_id)
        return dict(m) if m else None

    def create_menu_item(self, item: dict[str, Any]) -> dict[str, Any]:
        self.menu[item["item_id"]] = dict(item)
        return dict(item)

    def update_menu_item(self, item_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        self.menu[item_id].update({**fields, "updated_at": utc_now_iso()})
        return dict(self.menu[item_id])

    def delete_menu_item(self, item_id: str) -> None:
        self.menu.pop(item_id, None)

    def create_order(self, order: dict[str, Any]) -> dict[str, Any]:
        self.orders[order["order_id"]] = dict(order)
        return dict(order)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        o = self.orders.get(order_id)
        return dict(o) if o else None

    def list_orders_by_customer(self, customer_id: str) -> list[dict[str, Any]]:
        return [dict(o) for o in self.orders.values() if o.get("customer_id") == customer_id]

    def list_orders_by_restaurant(self, restaurant_id: str) -> list[dict[str, Any]]:
        return [dict(o) for o in self.orders.values() if o.get("restaurant_id") == restaurant_id]

    def list_orders_by_status(self, status: str) -> list[dict[str, Any]]:
        return [dict(o) for o in self.orders.values() if o.get("status") == status]

    def list_orders_by_delivery_partner(self, delivery_partner_id: str) -> list[dict[str, Any]]:
        return [
            dict(o)
            for o in self.orders.values()
            if o.get("delivery_partner_id") == delivery_partner_id
        ]

    def update_order_status(
        self,
        order_id: str,
        expected_status: str,
        new_status: str,
        extra_fields: dict[str, Any] | None = None,
        claim_delivery_partner_id: str | None = None,
    ) -> dict[str, Any]:
        order = self.orders.get(order_id)
        if not order or order.get("status") != expected_status:
            raise ConflictError("Order state changed concurrently; please refresh.")
        if claim_delivery_partner_id and order.get("delivery_partner_id"):
            raise ConflictError("Order has already been claimed by another delivery partner.")
        order.update({"status": new_status, "updated_at": utc_now_iso(), **(extra_fields or {})})
        return dict(order)

    def publish_order_event(self, subject: str, payload: dict[str, Any]) -> None:
        self.published_events.append((subject, payload))


def create_app(repo: Any = None) -> Flask:
    """Application factory configuring Flask, CORS, JWT, DynamoDB, and SNS."""
    flask_env = os.getenv("FLASK_ENV", "development").strip().lower()
    jwt_secret = resolve_jwt_secret(flask_env)
    jwt_expires_minutes = int(os.getenv("JWT_ACCESS_TOKEN_EXPIRES_MINUTES", "60"))

    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("skydine")

    app = Flask(__name__)
    app.config["JWT_SECRET_KEY"] = jwt_secret
    app.config["JWT_EXPIRES_MINUTES"] = jwt_expires_minutes
    app.config["FLASK_ENV"] = flask_env

    cors_raw = os.getenv("CORS_ORIGIN", "http://localhost:5173,http://127.0.0.1:5173")
    cors_origins = [origin.strip() for origin in cors_raw.split(",") if origin.strip()]
    CORS(
        app,
        resources={r"/api/*": {"origins": cors_origins or "*"}},
        allow_headers=["Content-Type", "Authorization"],
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )

    if repo is None:
        region = os.getenv("AWS_REGION", "us-east-1")
        table_names = {
            "users": os.getenv("DYNAMODB_USERS_TABLE", "SkyDine_Users"),
            "restaurants": os.getenv("DYNAMODB_RESTAURANTS_TABLE", "SkyDine_Restaurants"),
            "menu": os.getenv("DYNAMODB_MENU_TABLE", "SkyDine_Menu"),
            "orders": os.getenv("DYNAMODB_ORDERS_TABLE", "SkyDine_Orders"),
        }
        if os.getenv("SKYDINE_USE_MEMORY_STORE", "").lower() == "true":
            logger.warning("Running with SKYDINE_USE_MEMORY_STORE=true (in-memory dev store).")
            repo = InMemoryRepository(region=region, table_names=table_names)
        else:
            repo = DynamoRepository(
                region=region,
                table_names=table_names,
                sns_topic_arn=os.getenv("SNS_ORDER_TOPIC_ARN", "").strip(),
            )

    app.extensions["repo"] = repo

    def issue_token(user: dict[str, Any]) -> str:
        now = datetime.now(timezone.utc)
        payload = {
            "sub": user["user_id"],
            "email": user["email"],
            "role": user["role"],
            "name": user["name"],
            "iat": now,
            "exp": now + timedelta(minutes=app.config["JWT_EXPIRES_MINUTES"]),
        }
        return jwt.encode(payload, app.config["JWT_SECRET_KEY"], algorithm="HS256")

    def require_auth(roles: set[str] | None = None):
        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                auth_header = request.headers.get("Authorization", "")
                if not auth_header.startswith("Bearer "):
                    return jsonify({"error": "Missing or invalid Authorization header."}), 401
                token = auth_header.split(" ", 1)[1].strip()
                try:
                    claims = jwt.decode(
                        token,
                        app.config["JWT_SECRET_KEY"],
                        algorithms=["HS256"],
                    )
                except jwt.ExpiredSignatureError:
                    return jsonify({"error": "Session expired. Please sign in again."}), 401
                except jwt.InvalidTokenError:
                    return jsonify({"error": "Invalid authentication token."}), 401

                user = repo.get_user_by_id(claims["sub"])
                if not user:
                    return jsonify({"error": "User account not found."}), 401

                if roles and user.get("role") not in roles:
                    return jsonify({"error": "You do not have permission for this action."}), 403

                g.current_user = user
                return fn(*args, **kwargs)

            return wrapper

        return decorator

    def notify_order_event(subject: str, order: dict[str, Any]) -> None:
        try:
            repo.publish_order_event(
                subject,
                {
                    "order_id": order["order_id"],
                    "status": order["status"],
                    "restaurant_id": order["restaurant_id"],
                    "restaurant_name": order.get("restaurant_name", ""),
                    "customer_id": order["customer_id"],
                    "total": order["total"],
                    "updated_at": order["updated_at"],
                },
            )
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            logger.warning("SNS publish failed for order %s: %s", order["order_id"], exc)

    # --- Health Endpoints ---
    @app.get("/api/health")
    def health():
        return jsonify(
            {
                "status": "ok",
                "service": "skydine-api",
                "env": app.config["FLASK_ENV"],
                "timestamp": utc_now_iso(),
            }
        )

    @app.get("/api/health/aws")
    def health_aws():
        try:
            return jsonify(repo.check_aws_health())
        except NoCredentialsError:
            return (
                jsonify(
                    {
                        "status": "error",
                        "error": "NoCredentialsError: AWS credentials not found. "
                        "Verify the EC2 IAM Instance Profile or local AWS profile.",
                    }
                ),
                503,
            )
        except (ClientError, BotoCoreError) as exc:
            return jsonify({"status": "error", "error": str(exc)}), 503

    # --- Auth Endpoints ---
    @app.post("/api/auth/register")
    def register():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        role = (data.get("role") or "customer").strip().lower()
        phone = (data.get("phone") or "").strip()
        address = (data.get("address") or "").strip()

        if not name or not email or not password:
            return jsonify({"error": "Name, email, and password are required."}), 400
        if len(password) < 6:
            return jsonify({"error": "Password must be at least 6 characters."}), 400
        if role not in VALID_ROLES:
            return jsonify({"error": "Role must be customer, restaurant, or delivery."}), 400
        if repo.get_user_by_email(email):
            return jsonify({"error": "An account with this email already exists."}), 409

        now = utc_now_iso()
        user = {
            "user_id": f"usr_{uuid.uuid4().hex[:12]}",
            "name": name,
            "email": email,
            "password_hash": generate_password_hash(password, method="pbkdf2:sha256"),
            "role": role,
            "phone": phone,
            "address": address,
            "cart": {"restaurant_id": None, "restaurant_name": "", "items": []},
            "created_at": now,
            "updated_at": now,
        }
        repo.create_user(user)
        token = issue_token(user)
        return jsonify({"token": token, "user": public_user(user)}), 201

    @app.post("/api/auth/login")
    def login():
        data = request.get_json(silent=True) or {}
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""

        if not email or not password:
            return jsonify({"error": "Email and password are required."}), 400

        user = repo.get_user_by_email(email)
        if not user or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Invalid email or password."}), 401

        token = issue_token(user)
        return jsonify({"token": token, "user": public_user(user)})

    @app.get("/api/auth/me")
    @require_auth()
    def me():
        return jsonify({"user": public_user(g.current_user)})

    # --- Restaurants & Menu ---
    @app.get("/api/restaurants")
    def list_restaurants():
        search = (request.args.get("search") or "").strip().lower()
        cuisine = (request.args.get("cuisine") or "").strip().lower()
        only_open = request.args.get("is_open")

        restaurants = repo.list_restaurants()
        filtered = []
        for restaurant in restaurants:
            if search and (
                search not in restaurant.get("name", "").lower()
                and search not in restaurant.get("cuisine", "").lower()
                and search not in restaurant.get("description", "").lower()
            ):
                continue
            if cuisine and cuisine != "all" and restaurant.get("cuisine", "").lower() != cuisine:
                continue
            if only_open == "true" and not restaurant.get("is_open", True):
                continue
            filtered.append(restaurant)

        filtered.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return jsonify({"restaurants": filtered})

    @app.get("/api/restaurants/mine")
    @require_auth({"restaurant"})
    def list_my_restaurants():
        restaurants = repo.get_restaurants_by_owner(g.current_user["user_id"])
        restaurants.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return jsonify({"restaurants": restaurants})

    @app.get("/api/restaurants/<restaurant_id>")
    def get_restaurant_detail(restaurant_id: str):
        restaurant = repo.get_restaurant(restaurant_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404
        menu_items = repo.list_menu_items(restaurant_id)
        menu_items.sort(key=lambda item: (item.get("category", "Mains"), item.get("name", "")))
        return jsonify({"restaurant": restaurant, "menu": menu_items})

    @app.post("/api/restaurants")
    @require_auth({"restaurant"})
    def create_restaurant():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        cuisine = (data.get("cuisine") or "Multi-Cuisine").strip()
        address = (data.get("address") or "").strip()
        description = (data.get("description") or "").strip()

        if not name or not address:
            return jsonify({"error": "Restaurant name and address are required."}), 400

        delivery_fee = max(0.0, float(data.get("delivery_fee", 2.99)))
        eta_minutes = max(10, int(data.get("eta_minutes", 30)))
        now = utc_now_iso()
        restaurant = {
            "restaurant_id": f"rest_{uuid.uuid4().hex[:12]}",
            "owner_id": g.current_user["user_id"],
            "name": name,
            "cuisine": cuisine,
            "address": address,
            "description": description,
            "image_url": (data.get("image_url") or "").strip(),
            "delivery_fee": round(delivery_fee, 2),
            "eta_minutes": eta_minutes,
            "rating": 4.7,
            "is_open": bool(data.get("is_open", True)),
            "created_at": now,
            "updated_at": now,
        }
        repo.create_restaurant(restaurant)
        return jsonify({"restaurant": restaurant}), 201

    @app.put("/api/restaurants/<restaurant_id>")
    @require_auth({"restaurant"})
    def update_restaurant(restaurant_id: str):
        restaurant = repo.get_restaurant(restaurant_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404
        if restaurant["owner_id"] != g.current_user["user_id"]:
            return jsonify({"error": "You can only update your own restaurant."}), 403

        data = request.get_json(silent=True) or {}
        allowed = {}
        for field in ("name", "cuisine", "address", "description", "image_url"):
            if field in data and data[field] is not None:
                allowed[field] = str(data[field]).strip()
        if "delivery_fee" in data:
            allowed["delivery_fee"] = round(max(0.0, float(data["delivery_fee"])), 2)
        if "eta_minutes" in data:
            allowed["eta_minutes"] = max(10, int(data["eta_minutes"]))
        if "is_open" in data:
            allowed["is_open"] = bool(data["is_open"])

        if not allowed:
            return jsonify({"error": "No valid fields provided to update."}), 400

        updated = repo.update_restaurant(restaurant_id, allowed)
        return jsonify({"restaurant": updated})

    @app.post("/api/restaurants/<restaurant_id>/menu")
    @require_auth({"restaurant"})
    def add_menu_item(restaurant_id: str):
        restaurant = repo.get_restaurant(restaurant_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404
        if restaurant["owner_id"] != g.current_user["user_id"]:
            return jsonify({"error": "You can only add items to your own restaurant."}), 403

        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        price = data.get("price")
        if not name or price is None or float(price) <= 0:
            return jsonify({"error": "Item name and positive price are required."}), 400

        now = utc_now_iso()
        item = {
            "item_id": f"item_{uuid.uuid4().hex[:12]}",
            "restaurant_id": restaurant_id,
            "name": name,
            "description": (data.get("description") or "").strip(),
            "category": (data.get("category") or "Mains").strip(),
            "price": round(float(price), 2),
            "is_veg": bool(data.get("is_veg", False)),
            "is_available": bool(data.get("is_available", True)),
            "image_url": (data.get("image_url") or "").strip(),
            "created_at": now,
            "updated_at": now,
        }
        repo.create_menu_item(item)
        return jsonify({"item": item}), 201

    @app.put("/api/menu/<item_id>")
    @require_auth({"restaurant"})
    def update_menu_item(item_id: str):
        item = repo.get_menu_item(item_id)
        if not item:
            return jsonify({"error": "Menu item not found."}), 404
        restaurant = repo.get_restaurant(item["restaurant_id"])
        if not restaurant or restaurant["owner_id"] != g.current_user["user_id"]:
            return jsonify({"error": "You can only edit items in your own restaurant."}), 403

        data = request.get_json(silent=True) or {}
        allowed = {}
        for field in ("name", "description", "category", "image_url"):
            if field in data and data[field] is not None:
                allowed[field] = str(data[field]).strip()
        if "price" in data:
            price = float(data["price"])
            if price <= 0:
                return jsonify({"error": "Price must be greater than zero."}), 400
            allowed["price"] = round(price, 2)
        if "is_veg" in data:
            allowed["is_veg"] = bool(data["is_veg"])
        if "is_available" in data:
            allowed["is_available"] = bool(data["is_available"])

        if not allowed:
            return jsonify({"error": "No valid fields provided to update."}), 400

        updated = repo.update_menu_item(item_id, allowed)
        return jsonify({"item": updated})

    @app.delete("/api/menu/<item_id>")
    @require_auth({"restaurant"})
    def delete_menu_item(item_id: str):
        item = repo.get_menu_item(item_id)
        if not item:
            return jsonify({"error": "Menu item not found."}), 404
        restaurant = repo.get_restaurant(item["restaurant_id"])
        if not restaurant or restaurant["owner_id"] != g.current_user["user_id"]:
            return jsonify({"error": "You can only delete items from your own restaurant."}), 403

        repo.delete_menu_item(item_id)
        return jsonify({"deleted": True, "item_id": item_id})

    # --- Server-Synced Cart ---
    @app.get("/api/cart")
    @require_auth({"customer"})
    def get_cart():
        cart = g.current_user.get("cart") or {
            "restaurant_id": None,
            "restaurant_name": "",
            "items": [],
        }
        return jsonify({"cart": cart})

    @app.put("/api/cart")
    @require_auth({"customer"})
    def sync_cart():
        data = request.get_json(silent=True) or {}
        items = data.get("items") or []
        if not isinstance(items, list):
            return jsonify({"error": "Cart items must be a list."}), 400

        cleaned_items = []
        for entry in items:
            item_id = entry.get("item_id")
            qty = int(entry.get("quantity", 0))
            if not item_id or qty <= 0:
                continue
            menu_item = repo.get_menu_item(item_id)
            if not menu_item:
                continue
            cleaned_items.append(
                {
                    "item_id": menu_item["item_id"],
                    "name": menu_item["name"],
                    "price": menu_item["price"],
                    "quantity": qty,
                    "is_veg": menu_item.get("is_veg", False),
                }
            )

        restaurant_id = data.get("restaurant_id") if cleaned_items else None
        restaurant_name = (data.get("restaurant_name") or "").strip() if cleaned_items else ""
        if restaurant_id and not restaurant_name:
            restaurant = repo.get_restaurant(restaurant_id)
            restaurant_name = restaurant["name"] if restaurant else ""

        cart = {
            "restaurant_id": restaurant_id,
            "restaurant_name": restaurant_name,
            "items": cleaned_items,
        }
        saved = repo.update_user_cart(g.current_user["user_id"], cart)
        return jsonify({"cart": saved})

    @app.delete("/api/cart")
    @require_auth({"customer"})
    def clear_cart():
        empty_cart = {"restaurant_id": None, "restaurant_name": "", "items": []}
        saved = repo.update_user_cart(g.current_user["user_id"], empty_cart)
        return jsonify({"cart": saved})

    # --- Orders & Delivery ---
    @app.post("/api/orders")
    @require_auth({"customer"})
    def place_order():
        data = request.get_json(silent=True) or {}
        restaurant_id = (data.get("restaurant_id") or "").strip()
        delivery_address = (
            data.get("delivery_address") or g.current_user.get("address") or ""
        ).strip()
        notes = (data.get("notes") or "").strip()
        raw_items = data.get("items") or []

        if not restaurant_id or not raw_items:
            return jsonify({"error": "Restaurant and at least one menu item are required."}), 400
        if not delivery_address:
            return jsonify({"error": "Delivery address is required."}), 400

        restaurant = repo.get_restaurant(restaurant_id)
        if not restaurant:
            return jsonify({"error": "Restaurant not found."}), 404
        if not restaurant.get("is_open", True):
            return jsonify({"error": "This restaurant is currently closed."}), 400

        order_items = []
        subtotal = 0.0
        for entry in raw_items:
            item_id = entry.get("item_id")
            qty = int(entry.get("quantity", 0))
            if not item_id or qty <= 0:
                return jsonify({"error": "Each item requires a valid item_id and positive quantity."}), 400
            menu_item = repo.get_menu_item(item_id)
            if not menu_item or menu_item["restaurant_id"] != restaurant_id:
                return jsonify({"error": f"Menu item '{item_id}' does not belong to this restaurant."}), 400
            if not menu_item.get("is_available", True):
                return jsonify({"error": f"'{menu_item['name']}' is currently unavailable."}), 400

            line_total = round(float(menu_item["price"]) * qty, 2)
            subtotal += line_total
            order_items.append(
                {
                    "item_id": menu_item["item_id"],
                    "name": menu_item["name"],
                    "price": float(menu_item["price"]),
                    "quantity": qty,
                    "line_total": line_total,
                }
            )

        subtotal = round(subtotal, 2)
        delivery_fee = round(float(restaurant.get("delivery_fee", 2.99)), 2)
        tax = round(subtotal * 0.08, 2)
        total = round(subtotal + delivery_fee + tax, 2)
        now = utc_now_iso()

        order = {
            "order_id": f"ord_{uuid.uuid4().hex[:12]}",
            "customer_id": g.current_user["user_id"],
            "customer_name": g.current_user["name"],
            "customer_phone": g.current_user.get("phone", ""),
            "restaurant_id": restaurant_id,
            "restaurant_name": restaurant["name"],
            "restaurant_address": restaurant.get("address", ""),
            "delivery_partner_id": "",
            "delivery_partner_name": "",
            "delivery_address": delivery_address,
            "notes": notes,
            "items": order_items,
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "tax": tax,
            "total": total,
            "status": "PLACED",
            "created_at": now,
            "updated_at": now,
        }
        repo.create_order(order)
        repo.update_user_cart(
            g.current_user["user_id"],
            {"restaurant_id": None, "restaurant_name": "", "items": []},
        )
        notify_order_event(f"SkyDine Order Placed: {order['order_id']}", order)
        return jsonify({"order": order}), 201

    @app.get("/api/orders")
    @require_auth()
    def list_orders():
        user = g.current_user
        role = user["role"]
        orders: list[dict[str, Any]] = []

        if role == "customer":
            orders = repo.list_orders_by_customer(user["user_id"])
        elif role == "restaurant":
            my_restaurants = repo.get_restaurants_by_owner(user["user_id"])
            for rest in my_restaurants:
                orders.extend(repo.list_orders_by_restaurant(rest["restaurant_id"]))
        elif role == "delivery":
            available = repo.list_orders_by_status("READY_FOR_PICKUP")
            assigned = repo.list_orders_by_delivery_partner(user["user_id"])
            seen = {o["order_id"]: o for o in available}
            for o in assigned:
                seen[o["order_id"]] = o
            orders = list(seen.values())

        orders.sort(key=lambda o: o.get("created_at", ""), reverse=True)
        return jsonify({"orders": orders})

    @app.get("/api/orders/<order_id>")
    @require_auth()
    def get_order(order_id: str):
        order = repo.get_order(order_id)
        if not order:
            return jsonify({"error": "Order not found."}), 404

        user = g.current_user
        role = user["role"]
        authorized = False
        if role == "customer" and order["customer_id"] == user["user_id"]:
            authorized = True
        elif role == "restaurant":
            rest = repo.get_restaurant(order["restaurant_id"])
            authorized = bool(rest and rest["owner_id"] == user["user_id"])
        elif role == "delivery":
            authorized = (
                order.get("delivery_partner_id") == user["user_id"]
                or order.get("status") == "READY_FOR_PICKUP"
            )

        if not authorized:
            return jsonify({"error": "You are not authorized to view this order."}), 403
        return jsonify({"order": order})

    @app.patch("/api/orders/<order_id>/status")
    @require_auth()
    def update_order_status(order_id: str):
        data = request.get_json(silent=True) or {}
        next_status = (data.get("status") or "").strip().upper()
        if next_status not in ORDER_STATUSES:
            return jsonify({"error": f"Invalid status '{next_status}'."}), 400

        order = repo.get_order(order_id)
        if not order:
            return jsonify({"error": "Order not found."}), 404

        user = g.current_user
        role = user["role"]
        current_status = order["status"]

        allowed_next = ROLE_TRANSITIONS.get(role, {}).get(current_status, set())
        if next_status not in allowed_next:
            return (
                jsonify(
                    {
                        "error": f"Role '{role}' cannot transition order from "
                        f"'{current_status}' to '{next_status}'."
                    }
                ),
                400,
            )

        extra_fields: dict[str, Any] = {}
        claim_partner: str | None = None

        if role == "customer":
            if order["customer_id"] != user["user_id"]:
                return jsonify({"error": "You can only cancel your own orders."}), 403
        elif role == "restaurant":
            rest = repo.get_restaurant(order["restaurant_id"])
            if not rest or rest["owner_id"] != user["user_id"]:
                return jsonify({"error": "You can only update orders for your restaurant."}), 403
        elif role == "delivery":
            if current_status == "READY_FOR_PICKUP" and next_status == "OUT_FOR_DELIVERY":
                claim_partner = user["user_id"]
                extra_fields["delivery_partner_id"] = user["user_id"]
                extra_fields["delivery_partner_name"] = user["name"]
            elif order.get("delivery_partner_id") != user["user_id"]:
                return jsonify({"error": "This order is assigned to another delivery partner."}), 403

        try:
            updated = repo.update_order_status(
                order_id=order_id,
                expected_status=current_status,
                new_status=next_status,
                extra_fields=extra_fields,
                claim_delivery_partner_id=claim_partner,
            )
        except ConflictError as exc:
            return jsonify({"error": str(exc)}), 409

        notify_order_event(f"SkyDine Order {next_status}: {order_id}", updated)
        return jsonify({"order": updated})

    return app


if __name__ == "__main__":
    application = create_app()
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    port = int(os.getenv("FLASK_PORT", "5000"))
    application.run(host="0.0.0.0", port=port, debug=debug_mode)
else:
    # Expose WSGI app for Gunicorn (`gunicorn ... app:app`)
    app = create_app()
