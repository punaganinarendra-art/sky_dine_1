"""Unit and integration tests for the SkyDine Flask REST API."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import InMemoryRepository, create_app, resolve_jwt_secret


@pytest.fixture()
def client():
    repo = InMemoryRepository()
    app = create_app(repo=repo)
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client, repo


def register_and_login(test_client, name, email, role, address="123 Main St"):
    resp = test_client.post(
        "/api/auth/register",
        json={
            "name": name,
            "email": email,
            "password": "password123",
            "role": role,
            "address": address,
        },
    )
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_production_requires_real_jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "replace-with-a-64-char-random-secret")
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        resolve_jwt_secret("production")


def test_health_and_aws_503_without_credentials(client):
    test_client, _ = client
    res = test_client.get("/api/health")
    assert res.status_code == 200
    assert res.get_json()["status"] == "ok"

    aws_res = test_client.get("/api/health/aws")
    assert aws_res.status_code == 503
    assert "NoCredentialsError" in aws_res.get_json()["error"]


def test_full_order_lifecycle_and_rbac(client):
    test_client, repo = client

    owner = register_and_login(test_client, "Chef Mia", "chef@skydine.test", "restaurant")
    customer = register_and_login(test_client, "Alex", "alex@skydine.test", "customer")
    driver = register_and_login(test_client, "Sam", "sam@skydine.test", "delivery")

    # Customer cannot create a restaurant
    forbidden = test_client.post(
        "/api/restaurants",
        headers=auth_headers(customer["token"]),
        json={"name": "Unauthorized", "address": "1 Nowhere"},
    )
    assert forbidden.status_code == 403

    # Owner creates restaurant + menu item
    rest_res = test_client.post(
        "/api/restaurants",
        headers=auth_headers(owner["token"]),
        json={
            "name": "Spice Route",
            "cuisine": "Indian",
            "address": "42 Market St",
            "delivery_fee": 3.0,
            "eta_minutes": 25,
        },
    )
    assert rest_res.status_code == 201
    rest_id = rest_res.get_json()["restaurant"]["restaurant_id"]

    item_res = test_client.post(
        f"/api/restaurants/{rest_id}/menu",
        headers=auth_headers(owner["token"]),
        json={
            "name": "Butter Chicken",
            "category": "Mains",
            "price": 15.0,
            "is_veg": False,
        },
    )
    assert item_res.status_code == 201
    item_id = item_res.get_json()["item"]["item_id"]

    # Sync cart for customer
    cart_res = test_client.put(
        "/api/cart",
        headers=auth_headers(customer["token"]),
        json={
            "restaurant_id": rest_id,
            "restaurant_name": "Spice Route",
            "items": [{"item_id": item_id, "quantity": 2}],
        },
    )
    assert cart_res.status_code == 200
    assert len(cart_res.get_json()["cart"]["items"]) == 1

    # Customer places order (subtotal 30.0 + fee 3.0 + tax 2.4 = 35.4)
    order_res = test_client.post(
        "/api/orders",
        headers=auth_headers(customer["token"]),
        json={
            "restaurant_id": rest_id,
            "delivery_address": "99 Oak Ave",
            "items": [{"item_id": item_id, "quantity": 2}],
        },
    )
    assert order_res.status_code == 201
    order = order_res.get_json()["order"]
    assert order["status"] == "PLACED"
    assert order["total"] == 35.4

    # Cart should now be cleared
    cleared_cart = test_client.get("/api/cart", headers=auth_headers(customer["token"]))
    assert cleared_cart.get_json()["cart"]["items"] == []

    order_id = order["order_id"]

    # Delivery cannot claim before READY_FOR_PICKUP
    early = test_client.patch(
        f"/api/orders/{order_id}/status",
        headers=auth_headers(driver["token"]),
        json={"status": "OUT_FOR_DELIVERY"},
    )
    assert early.status_code == 400

    # Restaurant advances order: CONFIRMED -> PREPARING -> READY_FOR_PICKUP
    for next_status in ("CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
        step = test_client.patch(
            f"/api/orders/{order_id}/status",
            headers=auth_headers(owner["token"]),
            json={"status": next_status},
        )
        assert step.status_code == 200
        assert step.get_json()["order"]["status"] == next_status

    # Delivery claims and delivers order
    pickup = test_client.patch(
        f"/api/orders/{order_id}/status",
        headers=auth_headers(driver["token"]),
        json={"status": "OUT_FOR_DELIVERY"},
    )
    assert pickup.status_code == 200
    assert pickup.get_json()["order"]["delivery_partner_id"] == driver["user"]["user_id"]

    delivered = test_client.patch(
        f"/api/orders/{order_id}/status",
        headers=auth_headers(driver["token"]),
        json={"status": "DELIVERED"},
    )
    assert delivered.status_code == 200
    assert delivered.get_json()["order"]["status"] == "DELIVERED"
    assert len(repo.published_events) == 6
