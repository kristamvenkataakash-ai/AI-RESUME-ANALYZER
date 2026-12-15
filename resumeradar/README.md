# ResumeRadar — AI-Driven Resume Screening & Candidate Evaluation Platform

---

## 1. Abstract

**ResumeRadar** is a cloud-native, recruiter-focused resume screening and candidate evaluation web application built with **Python Flask**, **plain HTML/CSS/JavaScript**, and **Amazon Web Services (DynamoDB, SNS, IAM, EC2, and CloudWatch)**. Recruiters create structured Job Profiles, upload single or bulk PDF and DOCX resumes, and automatically extract candidate contact details, 165+ technical and soft skills, estimated years of experience, and education credentials strictly in memory. Each candidate receives an explainable **0–100 Match Score** and a verdict (**Strong Fit**, **Potential Fit**, or **Weak Fit**). All records persist in **Amazon DynamoDB**, high-scoring candidates (>= 80) trigger instant **Amazon SNS** email alerts, and a built-in rule-based recruiting assistant lets recruiters query their pipeline conversationally without relying on paid external AI APIs.

---

## 2. Problem Statement

Modern recruiting teams receive hundreds to thousands of resumes for every open technical or business role. Manual screening creates four major bottlenecks:
1. **High Time Cost**: Reviewing inconsistent PDF and DOCX layouts line-by-line consumes hours per role.
2. **Inconsistent Evaluation**: Different reviewers weight skills, experience, and credentials differently.
3. **Delayed Outreach**: Strong candidates are often lost to faster competitors when high-signal applicants sit unread in an inbox.
4. **Poor Visibility**: Spreadsheets and email attachments make it difficult to track upload history, spot top skills across the talent pool, or answer quick hiring-manager questions.

---

## 3. Objectives

- Provide secure recruiter registration and login using **bcrypt** password hashing and **JWT (2-hour expiry)** authentication.
- Parse **PDF** (`pdfplumber`) and **DOCX** (`python-docx`) resumes completely in memory without writing uploaded files to disk.
- Extract candidate name, email, phone number, 165+ normalized tech/soft skills, years of experience, education credentials, and an auto-generated summary.
- Compute a transparent **0–100 weighted Match Score** (70% skills, 20% experience, 10% education/keywords) and assign a clear verdict.
- Store users, job profiles, candidates/upload history, and chat logs in **Amazon DynamoDB** using on-demand billing and safe `Decimal` serialization.
- Trigger **Amazon SNS** email alerts on signup, when a candidate scores **80 or higher**, and on-demand via the Candidate Report's **Notify Team** button.
- Deliver an interactive **Radar & Signal** dashboard with plain-JavaScript Canvas/SVG charts, filterable candidate tables, upload history timeline, and a rule-based **Recruiting Assistant**.
- Deploy cleanly to **Amazon EC2** using Gunicorn, `systemd`, CloudWatch-ready logging, and a least-privilege **IAM Instance Role** (zero hard-coded AWS keys).

---

## 4. System Architecture

```text
+-------------------------------------------------------------------------+
|                     Recruiter Browser (HTML/CSS/JS)                     |
|  index | register | login | dashboard | upload | candidates | candidate |
|  jobs  | history  | Canvas/SVG Charts | Floating Rule-Based Chatbot     |
+------------------------------------+------------------------------------+
                                     | HTTPS / HTTP (Authorization: Bearer <JWT>)
                                     v
+-------------------------------------------------------------------------+
|                    Amazon EC2 (Amazon Linux 2023)                       |
|  systemd (resumeradar.service) -> Gunicorn -> Flask (resumeradar/app.py)|
|                                                                         |
|  +----------------------+   +----------------------+   +--------------+ |
|  | Auth & Security      |   | In-Memory Parser     |   | Rule-Based   | |
|  | bcrypt + PyJWT (2h)  |   | pdfplumber + docx    |   | Chatbot      | |
|  | Magic-Byte & 5MB chk |   | 165+ Skills + Scorer |   | /api/chat    | |
|  +----------------------+   +----------------------+   +--------------+ |
|                                                                         |
|  Attached IAM Role: ResumeRadarEC2Role (Temporary STS Credentials)      |
+-----------+---------------------------+-------------------------+-------+
            | Boto3                     | Boto3                   | CloudWatch Agent
            v                           v                         v
+-----------------------+   +-----------------------+   +-------------------+
|   Amazon DynamoDB     |   |      Amazon SNS       |   | Amazon CloudWatch |
|  (On-Demand Tables)   |   | Topic:                |   | Log Group:        |
| 1. ResumeRadar_Users  |   |  ResumeRadarAlerts    |   | /resumeradar/app  |
| 2. _JobProfiles       |   |  -> Email Subscribers |   | Requests, Uploads |
| 3. _Candidates        |   |  (Welcome, Score>=80, |   | Errors, SNS Logs  |
| 4. _ChatLogs          |   |   Notify Team)        |   +-------------------+
+-----------------------+   +-----------------------+
```

---

## 5. Folder Structure & Module Descriptions

```text
resumeradar/
 ├── app.py                 # Single-file Flask backend, AWS Boto3, parser, scorer, chatbot
 ├── requirements.txt       # Python dependencies
 ├── README.md              # Project & AWS documentation
 └── templates/
      ├── index.html        # Public landing page with animated radar sweep
      ├── register.html     # Recruiter registration form
      ├── login.html        # Recruiter sign-in form
      ├── dashboard.html    # KPI stats, Canvas/SVG charts, filter table, demo seeder, chatbot
      ├── upload.html       # Drag-and-drop multi-file PDF/DOCX upload & live results
      ├── candidates.html   # Full searchable/filterable/sortable candidate pipeline
      ├── candidate.html    # Single candidate report with glowing gauge & Notify Team
      ├── jobs.html         # Create and manage Job Profiles
      └── history.html      # Per-user chronological upload history timeline
```

### Core Modules Inside `app.py`
1. **Configuration & AWS Clients**: Reads `AWS_REGION`, `SNS_TOPIC_ARN`, and `JWT_SECRET` from environment variables and initializes `boto3.resource("dynamodb")` and `boto3.client("sns")` without static access keys.
2. **Auth & Middleware**: Provides `bcrypt` hashing, 2-hour `HS256` JWT generation, `@token_required` Bearer verification, and structured request/error logging.
3. **In-Memory Resume Parser**: Validates extensions (`.pdf`, `.docx`), 5 MB size cap, and binary magic headers (`%PDF-`, `PK\x03\x04`), then extracts text via `pdfplumber` or `python-docx` using `io.BytesIO`.
4. **Weighted Scoring Engine**: Matches 165+ skills, estimates years of experience from tenure text and date spans, detects degrees/certifications, and computes `Match Score = Skills (70%) + Experience (20%) + Education/Keywords (10%)`.
5. **Rule-Based Recruiting Assistant**: Parses natural-language recruiter questions (`top candidates for <job>`, `who knows <skill>`, `candidates missing <skill>`, `how many resumes this week`, `average score`, `show strong fits`) against DynamoDB and logs Q&A to `ResumeRadar_ChatLogs`.
6. **Demo Data Seeder**: `/api/seed-demo` populates 3 realistic job profiles and 8 candidates across Strong/Potential/Weak bands for live demos and presentations.

---

## 6. DynamoDB Table Design & Manual AWS Console Creation

All four tables use **On-demand (Pay-per-request)** capacity mode in your chosen region (default `us-east-1`).

| Table Name | Partition Key | Sort Key | Key Attributes |
| :--- | :--- | :--- | :--- |
| `ResumeRadar_Users` | `email` (String) | *(none)* | `user_id`, `name`, `company`, `password_hash`, `created_at` |
| `ResumeRadar_JobProfiles` | `user_email` (String) | `job_id` (String) | `title`, `required_skills` (List), `min_experience` (Number), `created_at` |
| `ResumeRadar_Candidates` | `user_email` (String) | `resume_id` (String) | `filename`, `candidate_name`, `candidate_email`, `phone`, `skills` (List), `experience_years`, `education` (List), `summary`, `job_id`, `job_title`, `match_score`, `matched_skills`, `missing_skills`, `verdict`, `uploaded_at`, `status` |
| `ResumeRadar_ChatLogs` | `user_email` (String) | `timestamp` (String) | `question`, `answer` |

### Step-by-Step AWS Console Instructions to Create Each Table

1. Open the **AWS Management Console** and navigate to **DynamoDB -> Tables -> Create table**.
2. **Table 1 — `ResumeRadar_Users`**:
   - **Table name**: `ResumeRadar_Users`
   - **Partition key**: `email` — Type: `String`
   - **Sort key**: *(leave blank)*
   - **Table settings**: Choose **Customize settings** -> **Capacity mode**: **On-demand**
   - Click **Create table**.
3. **Table 2 — `ResumeRadar_JobProfiles`**:
   - **Table name**: `ResumeRadar_JobProfiles`
   - **Partition key**: `user_email` — Type: `String`
   - **Sort key**: `job_id` — Type: `String`
   - **Capacity mode**: **On-demand**
   - Click **Create table**.
4. **Table 3 — `ResumeRadar_Candidates`**:
   - **Table name**: `ResumeRadar_Candidates`
   - **Partition key**: `user_email` — Type: `String`
   - **Sort key**: `resume_id` — Type: `String`
   - **Capacity mode**: **On-demand**
   - Click **Create table**.
5. **Table 4 — `ResumeRadar_ChatLogs`**:
   - **Table name**: `ResumeRadar_ChatLogs`
   - **Partition key**: `user_email` — Type: `String`
   - **Sort key**: `timestamp` — Type: `String`
   - **Capacity mode**: **On-demand**
   - Click **Create table**.

> **Decimal Handling Note**: DynamoDB rejects Python `float` types. `app.py` includes recursive `to_decimal()` and `from_decimal()` helpers to convert floats to `Decimal` before writes and back to native JSON numbers on reads.

---

## 7. API Endpoint Reference

| Method | Route | Auth Required | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | No | Health check returning service status, AWS region, SNS status, and UTC time |
| `POST` | `/api/register` | No | Register a recruiter, hash password with bcrypt, send SNS welcome email, return JWT |
| `POST` | `/api/login` | No | Authenticate recruiter email & password, return 2-hour JWT |
| `GET` | `/api/me` | Bearer JWT | Return current authenticated recruiter profile |
| `GET` | `/api/jobs` | Bearer JWT | List all job profiles created by the authenticated recruiter |
| `POST` | `/api/jobs` | Bearer JWT | Create a new job profile (`title`, `required_skills`, `min_experience`) |
| `DELETE` | `/api/jobs/<job_id>` | Bearer JWT | Delete a job profile owned by the recruiter |
| `POST` | `/api/upload` | Bearer JWT | Upload one or more PDF/DOCX resumes (`files`, `job_id`), parse in memory, score, save, SNS alert if >= 80 |
| `GET` | `/api/candidates` | Bearer JWT | List recruiter's candidates with `search`, `job_id`, `verdict`, and `sort` query parameters |
| `GET` | `/api/candidates/<resume_id>` | Bearer JWT | Retrieve full single candidate report |
| `DELETE` | `/api/candidates/<resume_id>` | Bearer JWT | Delete a candidate record owned by the recruiter |
| `POST` | `/api/candidates/<resume_id>/notify` | Bearer JWT | Publish a team review alert for this candidate via Amazon SNS |
| `GET` | `/api/dashboard` | Bearer JWT | Aggregate KPI cards, score distribution, top 10 skills, verdict breakdown, and recent candidates |
| `GET` | `/api/history` | Bearer JWT | Chronological upload history for the recruiter |
| `POST` | `/api/chat` | Bearer JWT | Ask the rule-based recruiting assistant a question and save Q&A to `ResumeRadar_ChatLogs` |
| `GET` | `/api/chat/history` | Bearer JWT | Retrieve the latest 15 chat interactions |
| `POST` | `/api/seed-demo` | Bearer JWT | Seed 3 job profiles and 8 realistic candidates for demonstrations |

---

## 8. Security Measures

- **Password Hashing**: Passwords require at least 8 characters and are hashed with salted `bcrypt` (`bcrypt.gensalt()`). Plaintext passwords are never stored or logged.
- **Stateless JWT Auth**: Signed `HS256` tokens with a 2-hour expiry. Every protected endpoint validates `Authorization: Bearer <token>` and scopes DynamoDB queries strictly to `user_email` from the verified token (preventing cross-account access).
- **Zero Hard-Coded AWS Credentials**: Boto3 uses the attached EC2 IAM Instance Role (`ResumeRadarEC2Role`) in production and `~/.aws/credentials` (`aws configure`) locally.
- **Strict File Validation & In-Memory Parsing**: Uploads are checked for allowed extensions (`.pdf`, `.docx`), 5 MB max size, and binary magic bytes (`%PDF-` or `PK\x03\x04`) and parsed exclusively inside `io.BytesIO`—never written to the server filesystem.
- **Output Escaping (XSS Prevention)**: All HTML templates escape dynamic values (`candidate_name`, `filename`, `skills`, `summary`, etc.) via `escapeHtml()` or `textContent` before DOM insertion.

---

## 9. AWS Setup Guide

### Step A: Amazon SNS Setup
1. Open **AWS Console -> Simple Notification Service (SNS) -> Topics -> Create topic**.
2. Choose **Standard** type and name the topic **`ResumeRadarAlerts`**.
3. Click **Create topic** and copy the **ARN** (e.g., `arn:aws:sns:us-east-1:123456789012:ResumeRadarAlerts`).
4. Inside the topic, click **Create subscription**:
   - **Protocol**: `Email`
   - **Endpoint**: Your recruiter email address
5. Open your email inbox and click **Confirm subscription** in the AWS confirmation email.
6. Set `SNS_TOPIC_ARN` in your environment (or paste it into `SNS_TOPIC_ARN` at the top of `app.py`).

### Step B: AWS IAM Least-Privilege Role (`ResumeRadarEC2Role`)
1. Open **AWS Console -> IAM -> Policies -> Create policy -> JSON** and paste the following policy (replace `<REGION>` and `<ACCOUNT_ID>` with your actual AWS region and 12-digit account ID):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ResumeRadarDynamoDBAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:Scan"
      ],
      "Resource": [
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/ResumeRadar_Users",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/ResumeRadar_JobProfiles",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/ResumeRadar_Candidates",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/ResumeRadar_ChatLogs"
      ]
    },
    {
      "Sid": "ResumeRadarSNSPublish",
      "Effect": "Allow",
      "Action": [
        "sns:Publish"
      ],
      "Resource": "arn:aws:sns:<REGION>:<ACCOUNT_ID>:ResumeRadarAlerts"
    }
  ]
}
```

2. Name the policy **`ResumeRadarAppPolicy`** and click **Create policy**.
3. Go to **IAM -> Roles -> Create role**:
   - **Trusted entity**: AWS service -> **EC2**
   - Attach **`ResumeRadarAppPolicy`** (and optionally `CloudWatchAgentServerPolicy` if streaming logs to CloudWatch).
   - Name the role **`ResumeRadarEC2Role`** and click **Create role**.

---

## 10. Amazon EC2 Deployment Guide

### 1. Launch EC2 Instance
- Go to **EC2 -> Launch instance**:
  - **AMI**: Amazon Linux 2023
  - **Instance type**: `t3.micro` or `t2.micro` (Free Tier eligible)
  - **Key pair**: Create/select your `.pem` key pair
  - **Security Group inbound rules**:
    - SSH (`TCP 22`) from **My IP**
    - Custom TCP (`TCP 5000`) from `0.0.0.0/0` (or HTTP `TCP 80` if placing Nginx in front)
  - **Advanced details -> IAM instance profile**: Select **`ResumeRadarEC2Role`**

### 2. Connect & Install Application
```bash
ssh -i your-key.pem ec2-user@<EC2_PUBLIC_IP>

sudo dnf update -y
sudo dnf install -y python3 python3-pip git

# Upload or clone the resumeradar/ folder to /home/ec2-user/resumeradar
cd /home/ec2-user/resumeradar

python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 3. Test with Gunicorn
```bash
export AWS_REGION="us-east-1"
export SNS_TOPIC_ARN="arn:aws:sns:us-east-1:<ACCOUNT_ID>:ResumeRadarAlerts"
export JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

gunicorn --workers 2 --bind 0.0.0.0:5000 app:app
```
Visit `http://<EC2_PUBLIC_IP>:5000/health` to confirm `{"status": "healthy"}`.

### 4. Keep Running with `systemd`
Create `/etc/systemd/system/resumeradar.service`:

```ini
[Unit]
Description=ResumeRadar Flask Application (Gunicorn)
After=network.target

[Service]
User=ec2-user
Group=ec2-user
WorkingDirectory=/home/ec2-user/resumeradar
Environment="AWS_REGION=us-east-1"
Environment="SNS_TOPIC_ARN=arn:aws:sns:us-east-1:<ACCOUNT_ID>:ResumeRadarAlerts"
Environment="JWT_SECRET=replace-with-a-64-char-random-hex-secret"
ExecStart=/home/ec2-user/resumeradar/venv/bin/gunicorn --workers 2 --bind 0.0.0.0:5000 --access-logfile /var/log/resumeradar.log --error-logfile /var/log/resumeradar.log app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Create the log file, enable, and start the service:
```bash
sudo touch /var/log/resumeradar.log
sudo chown ec2-user:ec2-user /var/log/resumeradar.log

sudo systemctl daemon-reload
sudo systemctl enable resumeradar
sudo systemctl start resumeradar
sudo systemctl status resumeradar
```

### 5. Optional: Stream Logs to Amazon CloudWatch
```bash
sudo dnf install -y amazon-cloudwatch-agent
```
Create `/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json`:
```json
{
  "logs": {
    "logs_collected": {
      "files": {
        "collect_list": [
          {
            "file_path": "/var/log/resumeradar.log",
            "log_group_name": "/resumeradar/app",
            "log_stream_name": "{instance_id}"
          }
        ]
      }
    }
  }
}
```
Start the agent:
```bash
sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
  -a fetch-config -m ec2 \
  -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json -s
```

---

## 11. Local Testing Guide (Laptop with `aws configure`)

1. Install AWS CLI v2 and configure a development IAM user with `ResumeRadarAppPolicy`:
   ```bash
   aws configure
   # Enter AWS Access Key ID, Secret Access Key, Default region (e.g. us-east-1), output format (json)
   ```
2. Install Python dependencies and run Flask:
   ```bash
   cd resumeradar
   python3 -m venv venv
   source venv/bin/activate        # On Windows: venv\Scripts\activate
   pip install -r requirements.txt

   export AWS_REGION="us-east-1"
   export SNS_TOPIC_ARN="arn:aws:sns:us-east-1:<ACCOUNT_ID>:ResumeRadarAlerts"
   export JWT_SECRET="local-dev-secret-change-me"
   python app.py
   ```
3. Open `http://127.0.0.1:5000` in your browser.

---

## 12. How to Test Each Feature

1. **Landing & Health**: Open `/` to view the animated radar sweep; open `/health` to verify HTTP `200` JSON output.
2. **Register & SNS Welcome**: Visit `/register`, create a recruiter account, verify redirect to `/dashboard`, and check your SNS email inbox for the welcome notification.
3. **Load Demo Data**: On `/dashboard`, click **Load Demo Data** (`POST /api/seed-demo`). Confirm KPI cards, Canvas Score Distribution chart, Top 10 Skills chart, SVG Verdict Donut, and Recent Candidates table populate immediately.
4. **Job Profiles**: Go to `/jobs`, create a new profile (e.g., *Backend Python Developer*, skills: `Python, Flask, AWS, DynamoDB, Docker`, min exp: `2`), and verify it persists on reload.
5. **Multi-File Upload & Parsing**: Go to `/upload`, select your Job Profile, drag and drop a PDF or DOCX resume (under 5 MB), watch the progress bar, and review extracted skills, score, and verdict. If score >= 80, verify the SNS email alert arrives.
6. **Candidate Signal Report & Notify Team**: Click any candidate to open `/candidate/<resume_id>`. Inspect the circular gauge, green matched chips, red missing chips, summary, and click **Notify Team** to trigger an SNS alert.
7. **Filters & Upload History**: Visit `/candidates` to test search, job filter, verdict tabs, and score sorting. Visit `/history` to confirm chronological timestamps and status.
8. **Recruiting Assistant**: Open the floating **Ask Assistant** drawer and click quick replies or type *"Top candidates for Senior Cloud Engineer"*, *"Who knows Python"*, *"Candidates missing Kubernetes"*, *"Average score"*, and *"How many resumes this week"*.
9. **Auth Expiry Guard**: Sign out or clear `localStorage` and try opening `/dashboard`—confirm automatic redirect to `/login`.

---

## 13. Limitations

- **Scanned / Image-Only PDFs**: `pdfplumber` extracts embedded digital text; scanned image PDFs without an OCR text layer will yield minimal text.
- **Rule-Based Matching**: Skill extraction matches exact dictionary terms and job-required keywords rather than semantic synonyms (e.g., inferring "K8s" unless listed).
- **Single-Node EC2 Scaling**: Running Gunicorn on one EC2 instance does not auto-scale across Availability Zones without an Application Load Balancer and Auto Scaling Group.

---

## 14. Future Enhancements

1. **Amazon S3 Pre-Signed Uploads**: Upload original PDF/DOCX files directly from the browser to a private encrypted S3 bucket using short-lived pre-signed URLs so recruiters can download original resumes later.
2. **Serverless Migration (Lambda + API Gateway + AWS SAM)**: Package the Flask API and parser into AWS Lambda functions triggered by S3 upload events and fronted by Amazon API Gateway for pay-per-invocation scaling.
3. **ML-Based Semantic Ranking & OCR**: Add Amazon Textract for scanned PDFs and sentence-embedding cosine similarity to rank nuanced domain experience beyond keyword matching.
4. **HTTPS with ACM + Nginx/ALB**: Terminate TLS via AWS Certificate Manager and an Application Load Balancer with custom domain routing via Route 53.
