# SkyDine

**Next-Gen Online Food Delivery Platform Powered by Flask and AWS**

SkyDine connects **Customers**, **Restaurant Partners**, and **Delivery Partners** through a responsive React + Tailwind CSS frontend and a Python/Flask REST API backed by **Amazon DynamoDB**, **Amazon SNS**, **AWS IAM**, and **Amazon EC2**.

---

## Project Structure

```text
Food Delivery/
├── aws/
│   ├── AWS_SETUP.md                 # Step-by-step AWS resource & EC2 guide
│   ├── nginx.conf                   # Nginx reverse proxy (React SPA + /api/ proxy)
│   ├── setup_dynamodb.py            # Boto3 script to create all 4 DynamoDB tables + GSIs
│   ├── skydine-ec2-iam-policy.json  # Least-privilege IAM policy for EC2 role
│   └── skydine.service              # systemd service running Gunicorn
├── backend/
│   ├── app.py                       # Flask REST API, JWT + RBAC, Boto3 DynamoDB & SNS
│   ├── gunicorn.conf.py             # Production Gunicorn WSGI configuration
│   └── requirements.txt             # Python dependencies
├── frontend/
│   ├── public/
│   ├── src/
│   │   ├── components/              # Reusable UI components (Navbar, Cards, OrderTracker, etc.)
│   │   ├── context/                 # AuthContext (JWT) & CartContext (server-synced)
│   │   ├── pages/                   # Landing, Login, Register, Customer/Restaurant/Delivery Dashboards
│   │   ├── services/api.js          # Centralized Flask REST API client
│   │   ├── utils/formatters.js      # Formatting & role routing helpers
│   │   ├── App.jsx
│   │   └── index.css                # Tailwind CSS v4 theme (orange, white, dark navy)
│   ├── index.html
│   ├── package.json
│   └── vite.config.js
├── .env.example                     # Sample environment variables (no secrets)
├── .gitignore
└── README.md
```

---

## Local Development Setup

### 1. Configure Environment Variables
Copy `.env.example` to `.env` in the project root:
```bash
cp .env.example .env
```
For local development, set:
- `FLASK_ENV=development`
- `FLASK_DEBUG=true`
- `JWT_SECRET_KEY=<your-random-secret>`
- `AWS_REGION=us-east-1`
- `SNS_ORDER_TOPIC_ARN=<your-sns-topic-arn>` (optional locally; required for live SNS publishing)
- `VITE_API_BASE_URL=http://localhost:5000/api`

### 2. Run the Flask Backend
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```
On macOS/Linux:
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```
API runs at `http://localhost:5000` (health: `/api/health`, AWS check: `/api/health/aws`).

### 3. Run the React Frontend
```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```
Frontend runs at `http://localhost:5173`. *(Use `npm run dev` on macOS/Linux or if PowerShell script execution is enabled.)*

### 4. Generate Production React Build
For EC2 behind Nginx (where `/api` is reverse-proxied to Flask):
```bash
cd frontend
VITE_API_BASE_URL=/api npm run build
```
Output is generated in `frontend/dist/`.

---

## GitHub Upload Instructions

Verify sensitive files (`.env`, `*.pem`, `backend/.venv/`, `frontend/node_modules/`, `frontend/dist/`) are ignored by `.gitignore`, then push:

```bash
git init
git add .
git status   # Confirm .env and .pem files are NOT listed
git commit -m "Prepare SkyDine full-stack application for AWS EC2 deployment"
git branch -M main
git remote add origin https://github.com/<your-username>/skydine.git
git push -u origin main
```

---

## AWS Resource Setup Summary

Detailed instructions live in [`aws/AWS_SETUP.md`](aws/AWS_SETUP.md).

1. **Amazon DynamoDB:** Run `python aws/setup_dynamodb.py` to create:
   - `SkyDine_Users` (PK: `user_id`, GSI: `email-index`)
   - `SkyDine_Restaurants` (PK: `restaurant_id`, GSI: `owner_id-index`)
   - `SkyDine_Menu` (PK: `item_id`, GSI: `restaurant_id-index`)
   - `SkyDine_Orders` (PK: `order_id`, GSIs: `customer_id-index`, `restaurant_id-index`, `status-index`, `delivery_partner_id-index`)
2. **Amazon SNS:** Create standard topic `SkyDineOrderUpdates`, copy its ARN to `SNS_ORDER_TOPIC_ARN`, and subscribe an email/SMS endpoint.
3. **AWS IAM:** Replace `YOUR_AWS_REGION` and `YOUR_AWS_ACCOUNT_ID` in `aws/skydine-ec2-iam-policy.json`, create IAM policy `SkyDineEC2LeastPrivilegePolicy`, attach it to EC2 role `SkyDineEC2Role`, and assign that role as the **EC2 IAM Instance Profile** (never hardcode AWS keys).

---

## AWS EC2 Deployment Instructions (Amazon Linux 2023)

1. **Launch EC2 Instance:**
   - AMI: Amazon Linux 2023 (`t3.small` or `t3.micro` for testing).
   - IAM Instance Profile: `SkyDineEC2Role`.
   - Security Group inbound rules: Port `80` (HTTP), Port `443` (HTTPS), Port `22` (SSH from your IP only).

2. **Install System Packages & Clone Repository:**
   ```bash
   sudo dnf update -y
   sudo dnf install -y git python3 python3-pip nginx nodejs npm
   sudo mkdir -p /opt/skydine
   sudo chown -R ec2-user:ec2-user /opt/skydine
   git clone https://github.com/<your-username>/skydine.git /opt/skydine
   cd /opt/skydine
   ```

3. **Configure Environment File (`/opt/skydine/.env`):**
   ```bash
   cp /opt/skydine/.env.example /opt/skydine/.env
   # Generate a 64-char JWT secret:
   python3 -c "import secrets; print(secrets.token_hex(32))"
   ```
   Edit `/opt/skydine/.env` with:
   - `FLASK_ENV=production`
   - `FLASK_DEBUG=false`
   - `JWT_SECRET_KEY=<generated-64-char-hex>`
   - `CORS_ORIGIN=http://<EC2_PUBLIC_IP_OR_DOMAIN>`
   - `AWS_REGION=<your-region>`
   - `SNS_ORDER_TOPIC_ARN=<your-sns-topic-arn>`
   - `VITE_API_BASE_URL=/api`
   *(Do not add `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY`; Boto3 uses the EC2 IAM Instance Profile automatically.)*

4. **Provision DynamoDB Tables & Install Backend Dependencies:**
   ```bash
   cd /opt/skydine/backend
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   cd /opt/skydine
   /opt/skydine/backend/.venv/bin/python aws/setup_dynamodb.py
   ```

5. **Build the React Production Bundle:**
   ```bash
   cd /opt/skydine/frontend
   npm ci
   VITE_API_BASE_URL=/api npm run build
   ```

6. **Configure Gunicorn systemd Service & Nginx Reverse Proxy:**
   ```bash
   sudo cp /opt/skydine/aws/skydine.service /etc/systemd/system/skydine.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now skydine

   sudo cp /opt/skydine/aws/nginx.conf /etc/nginx/conf.d/skydine.conf
   sudo nginx -t
   sudo systemctl enable --now nginx
   ```

7. **Verify Deployment on EC2:**
   ```bash
   curl http://127.0.0.1:5000/api/health
   curl http://127.0.0.1/api/health/aws
   ```

---

## Troubleshooting

- **`NoCredentialsError` / HTTP `503` on `/api/health/aws`:** Confirm `SkyDineEC2Role` is attached to the EC2 instance as its IAM Instance Profile and IMDSv2 is enabled.
- **`ResourceNotFoundException` on DynamoDB calls:** Verify table names in `.env` match your region and run `python aws/setup_dynamodb.py`.
- **`RuntimeError: JWT_SECRET_KEY environment variable must be set...`:** Replace the placeholder `JWT_SECRET_KEY` in `.env` with a unique random secret when `FLASK_ENV=production`.
- **502 Bad Gateway from Nginx:** Check Gunicorn service logs with `sudo journalctl -u skydine -n 50 --no-pager` and verify `127.0.0.1:5000` is listening.
- **React Page Refresh Returns 404:** Ensure `try_files $uri $uri/ /index.html;` is active in `/etc/nginx/conf.d/skydine.conf` and `sudo nginx -t` passes.
- **CORS Errors in Browser:** Ensure `CORS_ORIGIN` in `.env` matches your exact frontend origin (`http://<EC2_IP>` or `https://<domain>`), or use `VITE_API_BASE_URL=/api` behind Nginx for same-origin requests.
- **Windows PowerShell `npm.ps1` Blocked:** Run `npm.cmd run dev` or `npm.cmd run build` instead of `npm`.
