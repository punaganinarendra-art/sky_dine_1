# SkyDine AWS Resource & EC2 Deployment Guide

This guide walks through provisioning Amazon DynamoDB, Amazon SNS, AWS IAM, and deploying SkyDine on an Amazon Linux 2023 EC2 instance.

---

## 1. Create the Least-Privilege IAM Policy & EC2 Role

Never store `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` on EC2. Instead, attach an IAM Instance Profile to your EC2 instance.

1. Open `aws/skydine-ec2-iam-policy.json` and replace:
   - `YOUR_AWS_REGION` (e.g. `us-east-1`)
   - `YOUR_AWS_ACCOUNT_ID` (your 12-digit AWS account ID)
2. Create the IAM policy:
   ```bash
   aws iam create-policy \
     --policy-name SkyDineEC2LeastPrivilegePolicy \
     --policy-document file://aws/skydine-ec2-iam-policy.json
   ```
3. Create the EC2 role and attach the policy:
   ```bash
   aws iam create-role \
     --role-name SkyDineEC2Role \
     --assume-role-policy-document '{
       "Version": "2012-10-17",
       "Statement": [{
         "Effect": "Allow",
         "Principal": {"Service": "ec2.amazonaws.com"},
         "Action": "sts:AssumeRole"
       }]
     }'

   aws iam attach-role-policy \
     --role-name SkyDineEC2Role \
     --policy-arn arn:aws:iam::<YOUR_AWS_ACCOUNT_ID>:policy/SkyDineEC2LeastPrivilegePolicy

   aws iam create-instance-profile --instance-profile-name SkyDineEC2Role
   aws iam add-role-to-instance-profile \
     --instance-profile-name SkyDineEC2Role \
     --role-name SkyDineEC2Role
   ```

---

## 2. Create the Amazon SNS Topic

1. Create a standard SNS topic for order lifecycle notifications:
   ```bash
   aws sns create-topic --name SkyDineOrderUpdates --region us-east-1
   ```
2. Copy the returned `TopicArn` into `SNS_ORDER_TOPIC_ARN` in `/opt/skydine/.env`.
3. Subscribe an email or SMS endpoint to receive order alerts:
   ```bash
   aws sns subscribe \
     --topic-arn arn:aws:sns:us-east-1:<YOUR_AWS_ACCOUNT_ID>:SkyDineOrderUpdates \
     --protocol email \
     --notification-endpoint ops@example.com
   ```
   Confirm the subscription link sent to your inbox.

---

## 3. Provision DynamoDB Tables & GSIs

`aws/setup_dynamodb.py` uses `PAY_PER_REQUEST` (on-demand) capacity and creates:

| Table | Partition Key | Global Secondary Indexes |
| --- | --- | --- |
| `SkyDine_Users` | `user_id` (`S`) | `email-index` (`email`) |
| `SkyDine_Restaurants` | `restaurant_id` (`S`) | `owner_id-index` (`owner_id`) |
| `SkyDine_Menu` | `item_id` (`S`) | `restaurant_id-index` (`restaurant_id`) |
| `SkyDine_Orders` | `order_id` (`S`) | `customer_id-index`, `restaurant_id-index`, `status-index`, `delivery_partner_id-index` |

Run from the repository root after activating the backend virtualenv:
```bash
/opt/skydine/backend/.venv/bin/python aws/setup_dynamodb.py
```

---

## 4. Launch & Configure EC2 (Amazon Linux 2023)

1. Launch an **Amazon Linux 2023** instance (`t3.small` or `t3.micro`).
2. Attach **IAM Instance Profile**: `SkyDineEC2Role` (ensure **IMDSv2** is enabled).
3. Configure Security Group inbound rules:
   - Port `80` (HTTP) from `0.0.0.0/0`
   - Port `443` (HTTPS) from `0.0.0.0/0`
   - Port `22` (SSH) from your IP only
4. Follow Steps 2–7 in the root `README.md` to clone the repo into `/opt/skydine`, configure `/opt/skydine/.env`, build `frontend/dist/`, and enable `skydine.service` and `nginx`.

---

## 5. Verification Commands

```bash
# Check Gunicorn systemd service
sudo systemctl status skydine
sudo journalctl -u skydine -n 50 --no-pager

# Verify Flask directly and through Nginx
curl -s http://127.0.0.1:5000/api/health
curl -s http://127.0.0.1/api/health/aws
```
