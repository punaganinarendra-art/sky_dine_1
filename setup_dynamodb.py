"""Provision the 4 Amazon DynamoDB tables and GSIs required by SkyDine."""

import os
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv

# Load root .env if present (safe no-op if using exported environment variables or EC2 IAM role)
ROOT_ENV = Path(__file__).resolve().parent.parent / ".env"
if ROOT_ENV.exists():
    load_dotenv(ROOT_ENV)

AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
USERS_TABLE = os.getenv("DYNAMODB_USERS_TABLE", "SkyDine_Users")
RESTAURANTS_TABLE = os.getenv("DYNAMODB_RESTAURANTS_TABLE", "SkyDine_Restaurants")
MENU_TABLE = os.getenv("DYNAMODB_MENU_TABLE", "SkyDine_Menu")
ORDERS_TABLE = os.getenv("DYNAMODB_ORDERS_TABLE", "SkyDine_Orders")


TABLE_DEFINITIONS = [
    {
        "TableName": USERS_TABLE,
        "KeySchema": [{"AttributeName": "user_id", "KeyType": "HASH"}],
        "AttributeDefinitions": [
            {"AttributeName": "user_id", "AttributeType": "S"},
            {"AttributeName": "email", "AttributeType": "S"},
        ],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "email-index",
                "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        "BillingMode": "PAY_PER_REQUEST",
    },
    {
        "TableName": RESTAURANTS_TABLE,
        "KeySchema": [{"AttributeName": "restaurant_id", "KeyType": "HASH"}],
        "AttributeDefinitions": [
            {"AttributeName": "restaurant_id", "AttributeType": "S"},
            {"AttributeName": "owner_id", "AttributeType": "S"},
        ],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "owner_id-index",
                "KeySchema": [{"AttributeName": "owner_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        "BillingMode": "PAY_PER_REQUEST",
    },
    {
        "TableName": MENU_TABLE,
        "KeySchema": [{"AttributeName": "item_id", "KeyType": "HASH"}],
        "AttributeDefinitions": [
            {"AttributeName": "item_id", "AttributeType": "S"},
            {"AttributeName": "restaurant_id", "AttributeType": "S"},
        ],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "restaurant_id-index",
                "KeySchema": [{"AttributeName": "restaurant_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        "BillingMode": "PAY_PER_REQUEST",
    },
    {
        "TableName": ORDERS_TABLE,
        "KeySchema": [{"AttributeName": "order_id", "KeyType": "HASH"}],
        "AttributeDefinitions": [
            {"AttributeName": "order_id", "AttributeType": "S"},
            {"AttributeName": "customer_id", "AttributeType": "S"},
            {"AttributeName": "restaurant_id", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "delivery_partner_id", "AttributeType": "S"},
        ],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "customer_id-index",
                "KeySchema": [{"AttributeName": "customer_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "restaurant_id-index",
                "KeySchema": [{"AttributeName": "restaurant_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "status-index",
                "KeySchema": [{"AttributeName": "status", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "delivery_partner_id-index",
                "KeySchema": [{"AttributeName": "delivery_partner_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        "BillingMode": "PAY_PER_REQUEST",
    },
]


def ensure_table(dynamodb_client, definition: dict) -> None:
    """Create a DynamoDB table if missing and wait until it becomes ACTIVE."""
    table_name = definition["TableName"]
    try:
        dynamodb_client.describe_table(TableName=table_name)
        print(f"[SKIP] Table '{table_name}' already exists.")
        return
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise

    print(f"[CREATE] Creating table '{table_name}' in region '{AWS_REGION}'...")
    dynamodb_client.create_table(**definition)
    waiter = dynamodb_client.get_waiter("table_exists")
    waiter.wait(TableName=table_name)
    print(f"[READY] Table '{table_name}' is ACTIVE.")


def main() -> None:
    client = boto3.client("dynamodb", region_name=AWS_REGION)
    for table_def in TABLE_DEFINITIONS:
        ensure_table(client, table_def)
    print("All SkyDine DynamoDB tables and GSIs are provisioned.")


if __name__ == "__main__":
    main()
