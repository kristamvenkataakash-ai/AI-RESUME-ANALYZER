"""
ResumeRadar - AI-Driven Resume Screening & Candidate Evaluation Platform
========================================================================
Single-file Python Flask backend integrating:
- Amazon DynamoDB (Users, JobProfiles, Candidates, ChatLogs)
- Amazon SNS (Welcome alerts, Strong-Fit >= 80 alerts, Team notifications)
- AWS IAM Role-based authentication (no hard-coded AWS keys)
- JWT (PyJWT) + bcrypt password hashing
- In-memory PDF (pdfplumber) and DOCX (python-docx) resume parsing
- Weighted 0-100 candidate scoring engine with 160+ skills dictionary
- Rule-based recruiting assistant chatbot (/api/chat)
- CloudWatch-ready structured logging and /health check
"""

import io
import logging
import os
import re
import secrets
import time
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps

import bcrypt
import boto3
import jwt
import pdfplumber
from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError
from docx import Document
from dotenv import load_dotenv
from flask import Flask, g, jsonify, render_template, request

# Load optional .env file for local development
load_dotenv()

# ==============================================================================
# CONFIGURATION (Set via environment variables or update defaults below)
# ==============================================================================
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# Paste your Amazon SNS Topic ARN here OR set SNS_TOPIC_ARN in environment
# Example: arn:aws:sns:us-east-1:123456789012:ResumeRadarAlerts
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "")

# JWT signing secret (always set a strong JWT_SECRET env var in production)
JWT_SECRET = os.environ.get("JWT_SECRET") or secrets.token_hex(32)
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_HOURS = 2

# DynamoDB Table Names
USERS_TABLE_NAME = "ResumeRadar_Users"
JOBS_TABLE_NAME = "ResumeRadar_JobProfiles"
CANDIDATES_TABLE_NAME = "ResumeRadar_Candidates"
CHATLOGS_TABLE_NAME = "ResumeRadar_ChatLogs"

# File Upload Constraints
MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB per resume
ALLOWED_EXTENSIONS = {"pdf", "docx"}

# ==============================================================================
# CLOUDWATCH-READY LOGGING SETUP
# ==============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
logger = logging.getLogger("ResumeRadar")

# ==============================================================================
# FLASK APP & AWS CLIENTS (Uses EC2 IAM Role automatically — NO hard-coded keys)
# ==============================================================================
app = Flask(__name__, template_folder="templates")
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB total multi-file request

dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
users_table = dynamodb.Table(USERS_TABLE_NAME)
jobs_table = dynamodb.Table(JOBS_TABLE_NAME)
candidates_table = dynamodb.Table(CANDIDATES_TABLE_NAME)
chatlogs_table = dynamodb.Table(CHATLOGS_TABLE_NAME)

sns_client = boto3.client("sns", region_name=AWS_REGION)


# ==============================================================================
# BUILT-IN SKILLS DICTIONARY (165+ Technical & Soft Skills)
# ==============================================================================
SKILLS_DICTIONARY = [
    # Programming Languages
    "Python", "JavaScript", "TypeScript", "Java", "C", "C++", "C#", "Go", "Rust",
    "Ruby", "PHP", "Swift", "Kotlin", "Scala", "R", "MATLAB", "Perl", "Dart",
    "SQL", "PL/SQL", "Bash", "Shell Scripting", "PowerShell", "HTML", "CSS",
    "SASS", "LESS", "GraphQL", "Solidity", "Objective-C", "Groovy", "Elixir",
    # Frontend & Web Frameworks
    "React", "Next.js", "Vue.js", "Angular", "Svelte", "jQuery", "Bootstrap",
    "Tailwind CSS", "Redux", "Webpack", "Vite", "REST API", "WebSockets",
    "Responsive Design", "Accessibility", "Figma", "UI/UX", "Adobe XD",
    # Backend Frameworks & APIs
    "Flask", "Django", "FastAPI", "Node.js", "Express.js", "NestJS",
    "Spring Boot", "Spring", ".NET", "ASP.NET", "Ruby on Rails", "Laravel",
    "Microservices", "gRPC", "OAuth", "JWT", "Gunicorn", "Nginx", "Apache",
    # Cloud & AWS
    "AWS", "EC2", "S3", "DynamoDB", "Lambda", "RDS", "SNS", "SQS", "IAM",
    "CloudWatch", "CloudFormation", "API Gateway", "ECS", "EKS", "VPC",
    "Route 53", "CloudFront", "Step Functions", "Cognito", "Azure", "GCP",
    "Google Cloud", "Serverless", "Terraform", "Ansible", "Pulumi",
    # DevOps, Containers & CI/CD
    "Docker", "Kubernetes", "Jenkins", "GitHub Actions", "GitLab CI", "CI/CD",
    "Git", "Linux", "Ubuntu", "Amazon Linux", "Prometheus", "Grafana",
    "Datadog", "ELK Stack", "Helm", "ArgoCD", "DevOps", "Site Reliability",
    # Databases & Caching
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "SQLite", "Oracle",
    "SQL Server", "Cassandra", "Elasticsearch", "Firebase", "Supabase",
    "Snowflake", "BigQuery", "Redshift", "Data Modeling", "ETL",
    # Data Science, AI & Machine Learning
    "Machine Learning", "Deep Learning", "Natural Language Processing", "NLP",
    "Computer Vision", "TensorFlow", "PyTorch", "Scikit-learn", "Pandas",
    "NumPy", "Matplotlib", "Seaborn", "Power BI", "Tableau", "Apache Spark",
    "Hadoop", "Kafka", "Airflow", "Data Analysis", "Data Visualization",
    "Statistics", "A/B Testing", "Generative AI", "LLMs", "LangChain",
    # Mobile, Security & QA Testing
    "React Native", "Flutter", "Android", "iOS", "Cybersecurity", "Penetration Testing",
    "OWASP", "SOC 2", "Network Security", "Unit Testing", "Pytest", "Jest",
    "Selenium", "Cypress", "Playwright", "Postman", "Swagger", "QA Automation",
    # Methodologies & Soft Skills
    "Agile", "Scrum", "Kanban", "Jira", "Confluence", "Project Management",
    "Product Management", "System Design", "Technical Writing", "Leadership",
    "Communication", "Problem Solving", "Teamwork", "Collaboration",
    "Critical Thinking", "Time Management", "Stakeholder Management",
    "Mentoring", "Presentation", "Strategic Planning", "Adaptability",
    "Analytical Thinking", "Customer Focus", "Conflict Resolution",
]

# Precompile case-insensitive boundary regexes for fast matching
SKILL_PATTERNS = []
for _skill in SKILLS_DICTIONARY:
    escaped = re.escape(_skill)
    # Use custom boundary so skills like C++, C#, .NET, Node.js match cleanly
    pattern = re.compile(r"(?<![A-Za-z0-9_])" + escaped + r"(?![A-Za-z0-9_])", re.IGNORECASE)
    SKILL_PATTERNS.append((_skill, pattern))

EDUCATION_KEYWORDS = [
    ("PhD", r"\b(ph\.?d\.?|doctorate|doctor of philosophy)\b"),
    ("Master's Degree", r"\b(m\.?s\.?|m\.?sc\.?|m\.?tech\.?|m\.?e\.?|mba|master(?:'s)?)\b"),
    ("Bachelor's Degree", r"\b(b\.?s\.?|b\.?sc\.?|b\.?tech\.?|b\.?e\.?|b\.?a\.?|bachelor(?:'s)?)\b"),
    ("Associate Degree", r"\b(a\.?s\.?|a\.?a\.?|associate(?:'s)?\s+degree)\b"),
    ("AWS Certified", r"\b(aws\s+certified|solutions\s+architect|cloud\s+practitioner|sysops|developer\s+associate)\b"),
    ("Cloud / Tech Certification", r"\b(certified|azure\s+fundamentals|cka|ckad|pmp|scrum\s+master|comptia|cissp)\b"),
    ("Computer Science / Engineering", r"\b(computer\s+science|software\s+engineering|information\s+technology|data\s+science|electrical\s+engineering)\b"),
]

IMPACT_KEYWORDS = [
    "architected", "led", "designed", "deployed", "optimized", "scaled",
    "automated", "built", "managed", "developed", "implemented", "improved",
    "reduced", "increased", "delivered", "mentored", "engineered",
]


# ==============================================================================
# UTILITY HELPERS (Decimal conversion, SNS, Validation)
# ==============================================================================
def to_decimal(obj):
    """Recursively convert floats to Decimal for DynamoDB compatibility."""
    if isinstance(obj, float):
        return Decimal(str(round(obj, 4)))
    if isinstance(obj, dict):
        return {k: to_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_decimal(item) for item in obj]
    return obj


def from_decimal(obj):
    """Recursively convert DynamoDB Decimal values back to int/float for JSON."""
    if isinstance(obj, Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    if isinstance(obj, dict):
        return {k: from_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_decimal(item) for item in obj]
    return obj


def utc_now_iso():
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_valid_email(email):
    """Validate email format."""
    return bool(re.match(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$", email or ""))


def publish_sns(subject, message):
    """Publish a notification message to Amazon SNS with structured logging."""
    if not SNS_TOPIC_ARN:
        logger.info("SNS_SKIP | SNS_TOPIC_ARN not configured | subject=%s", subject)
        return False, "SNS_TOPIC_ARN is not configured on the server."
    try:
        resp = sns_client.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=subject[:100],
            Message=message,
        )
        message_id = resp.get("MessageId", "unknown")
        logger.info("SNS_PUBLISH_OK | message_id=%s | subject=%s", message_id, subject)
        return True, message_id
    except (BotoCoreError, ClientError) as exc:
        logger.error("SNS_PUBLISH_ERROR | subject=%s | error=%s", subject, str(exc))
        return False, str(exc)


# ==============================================================================
# REQUEST LOGGING MIDDLEWARE (CloudWatch-Ready)
# ==============================================================================
@app.before_request
def start_timer():
    g.start_time = time.time()


@app.after_request
def log_request(response):
    duration_ms = round((time.time() - getattr(g, "start_time", time.time())) * 1000, 2)
    logger.info(
        "HTTP_REQUEST | method=%s | path=%s | status=%s | duration_ms=%s | ip=%s",
        request.method,
        request.path,
        response.status_code,
        duration_ms,
        request.remote_addr,
    )
    return response


@app.errorhandler(413)
def handle_file_too_large(_err):
    logger.warning("UPLOAD_REJECTED | reason=payload_too_large | path=%s", request.path)
    return jsonify({"error": "Upload exceeds the maximum allowed size (5 MB per file)."}), 413


@app.errorhandler(500)
def handle_internal_error(err):
    logger.error("INTERNAL_ERROR | path=%s | error=%s", request.path, str(err))
    return jsonify({"error": "An unexpected server error occurred. Check CloudWatch logs for details."}), 500


# ==============================================================================
# AUTHENTICATION DECORATOR (JWT Bearer Verification)
# ==============================================================================
def create_jwt_token(user_email, user_name, company):
    """Generate a signed HS256 JWT valid for JWT_EXPIRY_HOURS."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_email,
        "name": user_name,
        "company": company,
        "iat": now,
        "exp": now + timedelta(hours=JWT_EXPIRY_HOURS),
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    return token if isinstance(token, str) else token.decode("utf-8")


def token_required(fn):
    """Protect API endpoints using Authorization: Bearer <token>."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return jsonify({"error": "Authorization token is missing. Please log in."}), 401
        token = auth_header.split(" ", 1)[1].strip()
        if not token:
            return jsonify({"error": "Authorization token is empty. Please log in."}), 401
        try:
            decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            g.user_email = decoded["sub"]
            g.user_name = decoded.get("name", "Recruiter")
            g.user_company = decoded.get("company", "")
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Session expired. Please log in again."}), 401
        except jwt.InvalidTokenError:
            return jsonify({"error": "Invalid authentication token. Please log in again."}), 401
        return fn(*args, **kwargs)
    return wrapper


# ==============================================================================
# RESUME PARSING & CANDIDATE SCORING ENGINE
# ==============================================================================
def validate_resume_file(filename, file_bytes):
    """Validate file extension, size (<= 5 MB), and binary magic header."""
    if not filename or "." not in filename:
        return False, "Filename is missing a valid extension."
    ext = filename.rsplit(".", 1)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return False, "Unsupported file format. Only PDF and DOCX files are allowed."
    if len(file_bytes) == 0:
        return False, "Uploaded file is empty."
    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        return False, "File exceeds the 5 MB size limit."
    if ext == "pdf" and not file_bytes[:5].startswith(b"%PDF-"):
        return False, "Invalid PDF file signature."
    if ext == "docx" and not file_bytes[:4].startswith(b"PK\x03\x04"):
        return False, "Invalid DOCX archive signature."
    return True, ext


def extract_text_from_pdf(file_bytes):
    """Extract text from PDF bytes in memory using pdfplumber."""
    text_parts = []
    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text() or ""
            if page_text.strip():
                text_parts.append(page_text)
    return "\n".join(text_parts)


def extract_text_from_docx(file_bytes):
    """Extract paragraph and table text from DOCX bytes in memory using python-docx."""
    doc = Document(io.BytesIO(file_bytes))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                parts.append(row_text)
    return "\n".join(parts)


def extract_candidate_name(text, filename):
    """Heuristically extract the candidate's full name from the top of the resume."""
    skip_words = {
        "resume", "curriculum", "vitae", "cv", "profile", "summary",
        "contact", "experience", "education", "skills", "objective",
    }
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines[:8]:
        # Ignore lines containing emails, URLs, or lots of digits
        if "@" in line or "http" in line.lower() or sum(ch.isdigit() for ch in line) > 2:
            continue
        cleaned = re.sub(r"[^A-Za-z\s.\-']", "", line).strip()
        words = [w for w in cleaned.split() if w]
        if 2 <= len(words) <= 4:
            if not any(w.lower() in skip_words for w in words):
                return " ".join(w.capitalize() if w.isupper() else w for w in words)

    # Fallback: derive readable name from filename
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem = re.sub(r"[_\-]+", " ", stem)
    stem = re.sub(r"\b(resume|cv|final|updated|202\d)\b", "", stem, flags=re.IGNORECASE).strip()
    return stem.title() if stem else "Unknown Candidate"


def extract_experience_years(text):
    """Estimate years of experience from explicit mentions and employment year ranges."""
    candidates = []

    # Pattern 1: Explicit mentions like "5+ years of experience", "3.5 years experience"
    for match in re.finditer(
        r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:professional\s+|industry\s+|relevant\s+|work\s+)?(?:experience|exp)?",
        text,
        re.IGNORECASE,
    ):
        try:
            val = float(match.group(1))
            if 0 <= val <= 45:
                candidates.append(val)
        except ValueError:
            pass

    # Pattern 2: Date ranges like "2019 - 2024" or "2020 - Present"
    current_year = datetime.now(timezone.utc).year
    date_spans = []
    for match in re.finditer(
        r"\b(19[89]\d|20[0-2]\d)\s*(?:-|–|—|to)\s*(present|current|now|19[89]\d|20[0-2]\d)\b",
        text,
        re.IGNORECASE,
    ):
        start_yr = int(match.group(1))
        end_raw = match.group(2).lower()
        end_yr = current_year if end_raw in ("present", "current", "now") else int(end_raw)
        if 1985 <= start_yr <= end_yr <= current_year + 1:
            span = end_yr - start_yr
            if 0 <= span <= 40:
                date_spans.append((start_yr, end_yr))

    if date_spans:
        earliest = min(s for s, _ in date_spans)
        latest = max(e for _, e in date_spans)
        # Cap against education-only span heuristics by taking reasonable upper bound
        span_years = min(latest - earliest, 35)
        if span_years > 0:
            candidates.append(float(span_years))

    if not candidates:
        return 0.0
    return round(max(candidates), 1)


def extract_skills(text):
    """Extract all recognized skills from resume text using the 165+ skill dictionary."""
    found = []
    for canonical_name, pattern in SKILL_PATTERNS:
        if pattern.search(text):
            found.append(canonical_name)
    return sorted(set(found))


def extract_education(text):
    """Extract education credentials and certifications."""
    detected = []
    for label, regex in EDUCATION_KEYWORDS:
        if re.search(regex, text, re.IGNORECASE):
            detected.append(label)
    return detected if detected else ["Not Specified"]


def build_candidate_summary(name, exp_years, skills, education, job_title, score):
    """Generate a concise, human-readable screening summary."""
    exp_str = f"{exp_years:g} years of experience" if exp_years > 0 else "entry-level / unspecified experience"
    top_skills = ", ".join(skills[:5]) if skills else "general technical background"
    edu_str = education[0] if education and education[0] != "Not Specified" else "unspecified degree"
    return (
        f"{name} brings {exp_str} with core capabilities in {top_skills}. "
        f"Education profile indicates {edu_str}. Scored {score:.1f}/100 against the {job_title} profile."
    )


def score_candidate(extracted, job_profile):
    """
    Calculate Match Score (0-100):
    - 70% Weighted Skills Match
    - 20% Experience Match
    - 10% Education & Resume Keywords
    """
    required_skills = [s.strip() for s in job_profile.get("required_skills", []) if s.strip()]
    min_exp = float(job_profile.get("min_experience", 0) or 0)
    candidate_skills = extracted["skills"]
    candidate_skills_lower = {s.lower(): s for s in candidate_skills}
    raw_text_lower = extracted["raw_text"].lower()

    matched_skills = []
    missing_skills = []

    for req in required_skills:
        req_lower = req.lower()
        # Match either via normalized dictionary or direct word-boundary match in resume text
        direct_pattern = re.compile(
            r"(?<![A-Za-z0-9_])" + re.escape(req) + r"(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )
        if req_lower in candidate_skills_lower or direct_pattern.search(extracted["raw_text"]):
            matched_skills.append(req)
        else:
            missing_skills.append(req)

    # 1. Skills component (70 points)
    if required_skills:
        skills_score = (len(matched_skills) / len(required_skills)) * 70.0
    else:
        skills_score = min(len(candidate_skills) * 7.0, 70.0)

    # 2. Experience component (20 points)
    cand_exp = float(extracted["experience_years"])
    if min_exp <= 0:
        exp_score = 20.0
    else:
        exp_score = min(cand_exp / min_exp, 1.0) * 20.0

    # 3. Education & Impact Keywords component (10 points)
    edu_list = extracted["education"]
    edu_points = 0.0
    if "PhD" in edu_list or "Master's Degree" in edu_list:
        edu_points += 5.0
    elif "Bachelor's Degree" in edu_list:
        edu_points += 4.0
    elif "Associate Degree" in edu_list:
        edu_points += 3.0
    if "AWS Certified" in edu_list or "Cloud / Tech Certification" in edu_list:
        edu_points += 2.0

    impact_hits = sum(1 for kw in IMPACT_KEYWORDS if kw in raw_text_lower)
    keyword_points = min(impact_hits * 0.75, 4.0)
    edu_kw_score = min(edu_points + keyword_points, 10.0)

    total_score = round(min(max(skills_score + exp_score + edu_kw_score, 0.0), 100.0), 1)

    if total_score >= 75.0:
        verdict = "Strong Fit"
    elif total_score >= 50.0:
        verdict = "Potential Fit"
    else:
        verdict = "Weak Fit"

    return {
        "match_score": total_score,
        "matched_skills": matched_skills,
        "missing_skills": missing_skills,
        "verdict": verdict,
        "score_breakdown": {
            "skills": round(skills_score, 1),
            "experience": round(exp_score, 1),
            "education_keywords": round(edu_kw_score, 1),
        },
    }


def parse_resume_bytes(filename, file_bytes, ext):
    """Full resume extraction pipeline operating strictly in memory."""
    if ext == "pdf":
        raw_text = extract_text_from_pdf(file_bytes)
    else:
        raw_text = extract_text_from_docx(file_bytes)

    email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text)
    phone_match = re.search(
        r"(?:\+?\d{1,3}[\s.\-]?)?(?:\(?\d{3}\)?[\s.\-]?)?\d{3}[\s.\-]?\d{4}",
        raw_text,
    )

    candidate_name = extract_candidate_name(raw_text, filename)
    candidate_email = email_match.group(0) if email_match else "Not Found"
    phone = phone_match.group(0).strip() if phone_match else "Not Found"
    skills = extract_skills(raw_text)
    experience_years = extract_experience_years(raw_text)
    education = extract_education(raw_text)

    return {
        "raw_text": raw_text,
        "candidate_name": candidate_name,
        "candidate_email": candidate_email,
        "phone": phone,
        "skills": skills,
        "experience_years": experience_years,
        "education": education,
    }


# ==============================================================================
# HTML PAGE ROUTES (All templates live inside templates/)
# ==============================================================================
@app.route("/")
def page_index():
    return render_template("index.html")


@app.route("/register")
def page_register():
    return render_template("register.html")


@app.route("/login")
def page_login():
    return render_template("login.html")


@app.route("/dashboard")
def page_dashboard():
    return render_template("dashboard.html")


@app.route("/upload")
def page_upload():
    return render_template("upload.html")


@app.route("/candidates")
def page_candidates():
    return render_template("candidates.html")


@app.route("/candidate/<resume_id>")
def page_candidate_detail(resume_id):
    return render_template("candidate.html", resume_id=resume_id)


@app.route("/jobs")
def page_jobs():
    return render_template("jobs.html")


@app.route("/history")
def page_history():
    return render_template("history.html")


# ==============================================================================
# HEALTH CHECK ENDPOINT
# ==============================================================================
@app.route("/health", methods=["GET"])
def health_check():
    return jsonify({
        "status": "healthy",
        "service": "ResumeRadar",
        "region": AWS_REGION,
        "sns_configured": bool(SNS_TOPIC_ARN),
        "timestamp": utc_now_iso(),
    }), 200


# ==============================================================================
# AUTHENTICATION API ENDPOINTS
# ==============================================================================
@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    company = (data.get("company") or "").strip()
    password = data.get("password") or ""

    if len(name) < 2:
        return jsonify({"error": "Please enter your full name (at least 2 characters)."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid work email address."}), 400
    if len(company) < 2:
        return jsonify({"error": "Please enter your company or organization name."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters long."}), 400

    try:
        existing = users_table.get_item(Key={"email": email}).get("Item")
        if existing:
            return jsonify({"error": "An account with this email already exists."}), 409

        password_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        user_id = str(uuid.uuid4())
        created_at = utc_now_iso()

        users_table.put_item(
            Item={
                "email": email,
                "user_id": user_id,
                "name": name,
                "company": company,
                "password_hash": password_hash,
                "created_at": created_at,
            }
        )

        # Publish SNS welcome notification
        publish_sns(
            subject="Welcome to ResumeRadar",
            message=(
                f"Hello {name},\n\n"
                f"Welcome to ResumeRadar for {company}! Your recruiter account ({email}) is now active.\n"
                f"Start by creating a Job Profile and uploading PDF or DOCX resumes to receive instant candidate scores."
            ),
        )

        token = create_jwt_token(email, name, company)
        logger.info("USER_REGISTERED | email=%s | company=%s", email, company)

        return jsonify({
            "message": "Registration successful.",
            "token": token,
            "user": {
                "user_id": user_id,
                "name": name,
                "email": email,
                "company": company,
                "created_at": created_at,
            },
        }), 201
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=register | error=%s", str(exc))
        return jsonify({"error": "Database error during registration. Check AWS IAM & DynamoDB setup."}), 500


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not is_valid_email(email) or not password:
        return jsonify({"error": "Please enter both email and password."}), 400

    try:
        user = users_table.get_item(Key={"email": email}).get("Item")
        if not user:
            return jsonify({"error": "Invalid email or password."}), 401

        stored_hash = user.get("password_hash", "").encode("utf-8")
        if not bcrypt.checkpw(password.encode("utf-8"), stored_hash):
            return jsonify({"error": "Invalid email or password."}), 401

        token = create_jwt_token(email, user["name"], user.get("company", ""))
        logger.info("USER_LOGIN | email=%s", email)

        return jsonify({
            "message": "Login successful.",
            "token": token,
            "user": {
                "user_id": user.get("user_id"),
                "name": user.get("name"),
                "email": email,
                "company": user.get("company", ""),
            },
        }), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=login | error=%s", str(exc))
        return jsonify({"error": "Database error during login. Check AWS IAM & DynamoDB setup."}), 500


@app.route("/api/me", methods=["GET"])
@token_required
def api_me():
    return jsonify({
        "email": g.user_email,
        "name": g.user_name,
        "company": g.user_company,
    }), 200


# ==============================================================================
# JOB PROFILES API ENDPOINTS
# ==============================================================================
@app.route("/api/jobs", methods=["GET"])
@token_required
def api_list_jobs():
    try:
        resp = jobs_table.query(
            KeyConditionExpression=Key("user_email").eq(g.user_email)
        )
        items = from_decimal(resp.get("Items", []))
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return jsonify({"jobs": items}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=list_jobs | error=%s", str(exc))
        return jsonify({"error": "Could not load job profiles from DynamoDB."}), 500


@app.route("/api/jobs", methods=["POST"])
@token_required
def api_create_job():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    raw_skills = data.get("required_skills", [])
    min_exp_raw = data.get("min_experience", 0)

    if len(title) < 2:
        return jsonify({"error": "Job title must be at least 2 characters."}), 400

    if isinstance(raw_skills, str):
        required_skills = [s.strip() for s in raw_skills.split(",") if s.strip()]
    elif isinstance(raw_skills, list):
        required_skills = [str(s).strip() for s in raw_skills if str(s).strip()]
    else:
        required_skills = []

    if not required_skills:
        return jsonify({"error": "Please provide at least one required skill (comma-separated)."}), 400

    try:
        min_experience = float(min_exp_raw)
        if min_experience < 0 or min_experience > 40:
            return jsonify({"error": "Minimum experience must be between 0 and 40 years."}), 400
    except (TypeError, ValueError):
        return jsonify({"error": "Minimum experience must be a valid number."}), 400

    job_item = {
        "user_email": g.user_email,
        "job_id": f"job-{uuid.uuid4().hex[:10]}",
        "title": title,
        "required_skills": required_skills,
        "min_experience": min_experience,
        "created_at": utc_now_iso(),
    }

    try:
        jobs_table.put_item(Item=to_decimal(job_item))
        logger.info("JOB_CREATED | user=%s | job_id=%s | title=%s", g.user_email, job_item["job_id"], title)
        return jsonify({"message": "Job profile created.", "job": job_item}), 201
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=create_job | error=%s", str(exc))
        return jsonify({"error": "Failed to save job profile to DynamoDB."}), 500


@app.route("/api/jobs/<job_id>", methods=["DELETE"])
@token_required
def api_delete_job(job_id):
    try:
        jobs_table.delete_item(
            Key={"user_email": g.user_email, "job_id": job_id}
        )
        logger.info("JOB_DELETED | user=%s | job_id=%s", g.user_email, job_id)
        return jsonify({"message": "Job profile deleted."}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=delete_job | error=%s", str(exc))
        return jsonify({"error": "Failed to delete job profile."}), 500


# ==============================================================================
# RESUME UPLOAD, PARSING & SCORING ENDPOINT
# ==============================================================================
@app.route("/api/upload", methods=["POST"])
@token_required
def api_upload_resumes():
    job_id = (request.form.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"error": "Please select a target job profile before uploading."}), 400

    try:
        job = jobs_table.get_item(
            Key={"user_email": g.user_email, "job_id": job_id}
        ).get("Item")
        if not job:
            return jsonify({"error": "Selected job profile was not found."}), 404
        job = from_decimal(job)
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=fetch_job_for_upload | error=%s", str(exc))
        return jsonify({"error": "Could not load job profile."}), 500

    files = request.files.getlist("files")
    if not files:
        single = request.files.get("file")
        if single:
            files = [single]

    if not files:
        return jsonify({"error": "No resume files were uploaded."}), 400

    results = []
    errors = []

    for uploaded_file in files:
        filename = (uploaded_file.filename or "resume").strip()
        file_bytes = uploaded_file.read()

        valid, info = validate_resume_file(filename, file_bytes)
        if not valid:
            logger.warning("UPLOAD_INVALID | user=%s | file=%s | reason=%s", g.user_email, filename, info)
            errors.append({"filename": filename, "error": info})
            continue

        ext = info
        try:
            extracted = parse_resume_bytes(filename, file_bytes, ext)
            analysis = score_candidate(extracted, job)

            resume_id = f"res-{uuid.uuid4().hex[:10]}"
            uploaded_at = utc_now_iso()
            summary = build_candidate_summary(
                extracted["candidate_name"],
                extracted["experience_years"],
                extracted["skills"],
                extracted["education"],
                job["title"],
                analysis["match_score"],
            )

            candidate_record = {
                "user_email": g.user_email,
                "resume_id": resume_id,
                "filename": filename,
                "candidate_name": extracted["candidate_name"],
                "candidate_email": extracted["candidate_email"],
                "phone": extracted["phone"],
                "skills": extracted["skills"],
                "experience_years": extracted["experience_years"],
                "education": extracted["education"],
                "summary": summary,
                "job_id": job["job_id"],
                "job_title": job["title"],
                "match_score": analysis["match_score"],
                "matched_skills": analysis["matched_skills"],
                "missing_skills": analysis["missing_skills"],
                "verdict": analysis["verdict"],
                "uploaded_at": uploaded_at,
                "status": "Parsed",
            }

            candidates_table.put_item(Item=to_decimal(candidate_record))
            logger.info(
                "RESUME_UPLOADED | user=%s | resume_id=%s | candidate=%s | job=%s | score=%s | verdict=%s",
                g.user_email,
                resume_id,
                candidate_record["candidate_name"],
                job["title"],
                analysis["match_score"],
                analysis["verdict"],
            )

            # Publish SNS alert if score >= 80
            sns_sent = False
            if analysis["match_score"] >= 80.0:
                sns_sent, _ = publish_sns(
                    subject=f"Strong candidate found: {candidate_record['candidate_name']} for {job['title']}",
                    message=(
                        f"Strong candidate found: {candidate_record['candidate_name']} for {job['title']}\n\n"
                        f"Match Score: {analysis['match_score']}/100 ({analysis['verdict']})\n"
                        f"Email: {candidate_record['candidate_email']}\n"
                        f"Phone: {candidate_record['phone']}\n"
                        f"Experience: {candidate_record['experience_years']} years\n"
                        f"Matched Skills: {', '.join(analysis['matched_skills']) or 'None'}\n"
                        f"Summary: {summary}"
                    ),
                )

            candidate_record["sns_alert_sent"] = sns_sent
            results.append(candidate_record)

        except Exception as exc:
            logger.error("PARSE_ERROR | user=%s | file=%s | error=%s", g.user_email, filename, str(exc))
            errors.append({"filename": filename, "error": "Could not parse document text. Ensure the PDF/DOCX is not encrypted or corrupted."})

    status_code = 201 if results else 400
    return jsonify({
        "message": f"Processed {len(results)} resume(s)." if results else "No resumes could be processed.",
        "results": results,
        "errors": errors,
    }), status_code


# ==============================================================================
# CANDIDATES, DASHBOARD & HISTORY ENDPOINTS
# ==============================================================================
def fetch_user_candidates(user_email):
    """Query all candidate records for the authenticated recruiter."""
    resp = candidates_table.query(
        KeyConditionExpression=Key("user_email").eq(user_email)
    )
    return from_decimal(resp.get("Items", []))


@app.route("/api/candidates", methods=["GET"])
@token_required
def api_list_candidates():
    try:
        items = fetch_user_candidates(g.user_email)
        search = (request.args.get("search") or "").strip().lower()
        job_id = (request.args.get("job_id") or "").strip()
        verdict = (request.args.get("verdict") or "").strip()
        sort_by = (request.args.get("sort") or "score_desc").strip()

        if search:
            items = [
                c for c in items
                if search in (c.get("candidate_name") or "").lower()
                or search in (c.get("candidate_email") or "").lower()
                or search in (c.get("job_title") or "").lower()
                or any(search in s.lower() for s in c.get("skills", []))
            ]
        if job_id:
            items = [c for c in items if c.get("job_id") == job_id]
        if verdict:
            items = [c for c in items if c.get("verdict") == verdict]

        if sort_by == "score_asc":
            items.sort(key=lambda c: float(c.get("match_score", 0)))
        elif sort_by == "date_desc":
            items.sort(key=lambda c: c.get("uploaded_at", ""), reverse=True)
        elif sort_by == "name_asc":
            items.sort(key=lambda c: (c.get("candidate_name") or "").lower())
        else:
            items.sort(key=lambda c: float(c.get("match_score", 0)), reverse=True)

        return jsonify({"candidates": items}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=list_candidates | error=%s", str(exc))
        return jsonify({"error": "Could not load candidates from DynamoDB."}), 500


@app.route("/api/candidates/<resume_id>", methods=["GET"])
@token_required
def api_get_candidate(resume_id):
    try:
        item = candidates_table.get_item(
            Key={"user_email": g.user_email, "resume_id": resume_id}
        ).get("Item")
        if not item:
            return jsonify({"error": "Candidate report not found."}), 404
        return jsonify({"candidate": from_decimal(item)}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=get_candidate | error=%s", str(exc))
        return jsonify({"error": "Could not retrieve candidate report."}), 500


@app.route("/api/candidates/<resume_id>", methods=["DELETE"])
@token_required
def api_delete_candidate(resume_id):
    try:
        candidates_table.delete_item(
            Key={"user_email": g.user_email, "resume_id": resume_id}
        )
        logger.info("CANDIDATE_DELETED | user=%s | resume_id=%s", g.user_email, resume_id)
        return jsonify({"message": "Candidate removed."}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=delete_candidate | error=%s", str(exc))
        return jsonify({"error": "Could not delete candidate."}), 500


@app.route("/api/candidates/<resume_id>/notify", methods=["POST"])
@token_required
def api_notify_team(resume_id):
    try:
        item = candidates_table.get_item(
            Key={"user_email": g.user_email, "resume_id": resume_id}
        ).get("Item")
        if not item:
            return jsonify({"error": "Candidate not found."}), 404
        cand = from_decimal(item)

        subject = f"Team Review Request: {cand['candidate_name']} ({cand['match_score']}% match)"
        message = (
            f"Recruiter {g.user_name} ({g.user_email}) shared a candidate from ResumeRadar:\n\n"
            f"Candidate: {cand['candidate_name']}\n"
            f"Role: {cand['job_title']}\n"
            f"Match Score: {cand['match_score']}/100 ({cand['verdict']})\n"
            f"Email: {cand['candidate_email']}\n"
            f"Phone: {cand['phone']}\n"
            f"Experience: {cand['experience_years']} years\n"
            f"Matched Skills: {', '.join(cand.get('matched_skills', [])) or 'None'}\n"
            f"Missing Skills: {', '.join(cand.get('missing_skills', [])) or 'None'}\n\n"
            f"Summary:\n{cand.get('summary', '')}"
        )

        sent, detail = publish_sns(subject, message)
        if sent:
            return jsonify({"message": "Team notification published via Amazon SNS.", "message_id": detail}), 200
        return jsonify({
            "message": "Notification logged (configure SNS_TOPIC_ARN to deliver emails via Amazon SNS).",
            "sns_configured": False,
            "detail": detail,
        }), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=notify_team | error=%s", str(exc))
        return jsonify({"error": "Failed to process team notification."}), 500


@app.route("/api/dashboard", methods=["GET"])
@token_required
def api_dashboard():
    try:
        candidates = fetch_user_candidates(g.user_email)
        jobs_resp = jobs_table.query(
            KeyConditionExpression=Key("user_email").eq(g.user_email)
        )
        jobs = from_decimal(jobs_resp.get("Items", []))

        total_resumes = len(candidates)
        strong_fits = sum(1 for c in candidates if c.get("verdict") == "Strong Fit")
        potential_fits = sum(1 for c in candidates if c.get("verdict") == "Potential Fit")
        weak_fits = sum(1 for c in candidates if c.get("verdict") == "Weak Fit")

        avg_score = (
            round(sum(float(c.get("match_score", 0)) for c in candidates) / total_resumes, 1)
            if total_resumes
            else 0.0
        )

        week_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        uploads_this_week = sum(1 for c in candidates if (c.get("uploaded_at") or "") >= week_cutoff)

        # Score distribution buckets
        buckets = {"0-39": 0, "40-59": 0, "60-74": 0, "75-89": 0, "90-100": 0}
        skill_counter = Counter()
        for c in candidates:
            s = float(c.get("match_score", 0))
            if s < 40:
                buckets["0-39"] += 1
            elif s < 60:
                buckets["40-59"] += 1
            elif s < 75:
                buckets["60-74"] += 1
            elif s < 90:
                buckets["75-89"] += 1
            else:
                buckets["90-100"] += 1

            for sk in c.get("skills", []):
                skill_counter[sk] += 1

        top_skills = [{"skill": sk, "count": cnt} for sk, cnt in skill_counter.most_common(10)]
        recent = sorted(candidates, key=lambda c: c.get("uploaded_at", ""), reverse=True)

        return jsonify({
            "stats": {
                "total_resumes": total_resumes,
                "strong_fits": strong_fits,
                "average_score": avg_score,
                "uploads_this_week": uploads_this_week,
                "total_jobs": len(jobs),
            },
            "charts": {
                "score_distribution": buckets,
                "top_skills": top_skills,
                "verdict_breakdown": {
                    "Strong Fit": strong_fits,
                    "Potential Fit": potential_fits,
                    "Weak Fit": weak_fits,
                },
            },
            "candidates": recent,
            "jobs": jobs,
        }), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=dashboard | error=%s", str(exc))
        return jsonify({"error": "Failed to load dashboard metrics."}), 500


@app.route("/api/history", methods=["GET"])
@token_required
def api_history():
    try:
        candidates = fetch_user_candidates(g.user_email)
        candidates.sort(key=lambda c: c.get("uploaded_at", ""), reverse=True)
        history = [
            {
                "resume_id": c.get("resume_id"),
                "filename": c.get("filename"),
                "candidate_name": c.get("candidate_name"),
                "uploaded_at": c.get("uploaded_at"),
                "job_title": c.get("job_title"),
                "match_score": c.get("match_score"),
                "verdict": c.get("verdict"),
                "status": c.get("status", "Parsed"),
            }
            for c in candidates
        ]
        return jsonify({"history": history}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=history | error=%s", str(exc))
        return jsonify({"error": "Could not load upload history."}), 500


# ==============================================================================
# RULE-BASED CHATBOT ASSISTANT (/api/chat)
# ==============================================================================
def answer_chat_question(question, candidates, jobs):
    """Rule-based recruiting assistant querying the user's DynamoDB candidate records."""
    q = (question or "").strip()
    q_lower = q.lower()

    if not candidates and not any(k in q_lower for k in ("help", "job", "hello", "hi")):
        return (
            "You haven't uploaded any resumes yet. Go to Upload Resumes or click 'Load Demo Data' "
            "on the dashboard to test candidate screening right away."
        )

    # Intent 1: Top candidates (optionally for a specific job)
    top_match = re.search(r"(?:top|best|highest)\s+candidates?(?:\s+for\s+(.+))?", q_lower)
    if top_match:
        job_filter = (top_match.group(1) or "").strip(" ?.!")
        pool = candidates
        if job_filter:
            pool = [c for c in candidates if job_filter in (c.get("job_title") or "").lower()]
            if not pool:
                return f"I couldn't find any candidates screened for '{job_filter}'. Try listing your jobs or checking the exact job title."
        ranked = sorted(pool, key=lambda c: float(c.get("match_score", 0)), reverse=True)[:5]
        lines = [
            f"{i + 1}. {c['candidate_name']} — {c['match_score']}% ({c['verdict']}, {c['job_title']})"
            for i, c in enumerate(ranked)
        ]
        heading = f"Top candidates for '{job_filter}':" if job_filter else "Top candidates overall:"
        return heading + "\n" + "\n".join(lines)

    # Intent 2: Candidates missing a specific skill
    missing_match = re.search(
        r"(?:candidates?\s+missing|who\s+(?:is|are)\s+missing|missing\s+skill|lacking)\s+(.+)",
        q_lower,
    )
    if missing_match:
        skill_query = missing_match.group(1).strip(" ?.!")
        matches = [
            c for c in candidates
            if any(skill_query in s.lower() for s in c.get("missing_skills", []))
        ]
        if not matches:
            return f"No candidates are currently flagged as missing '{skill_query}'."
        matches.sort(key=lambda c: float(c.get("match_score", 0)), reverse=True)
        lines = [
            f"- {c['candidate_name']} ({c['match_score']}%, {c['job_title']})"
            for c in matches[:8]
        ]
        return f"Found {len(matches)} candidate(s) missing '{skill_query}':\n" + "\n".join(lines)

    # Intent 3: Who knows <skill>
    skill_match = re.search(
        r"(?:who\s+knows|who\s+has|candidates?\s+with|find\s+candidates?\s+with|skills?\s+in)\s+(.+)",
        q_lower,
    )
    if skill_match:
        skill_query = skill_match.group(1).strip(" ?.!")
        matches = [
            c for c in candidates
            if any(skill_query in s.lower() for s in c.get("skills", []))
        ]
        if not matches:
            return f"No screened candidates currently list '{skill_query}' on their resume."
        matches.sort(key=lambda c: float(c.get("match_score", 0)), reverse=True)
        lines = [
            f"- {c['candidate_name']} ({c['match_score']}%, {c['experience_years']} yrs, {c['job_title']})"
            for c in matches[:8]
        ]
        return f"Found {len(matches)} candidate(s) with '{skill_query}':\n" + "\n".join(lines)

    # Intent 4: How many resumes this week
    if "this week" in q_lower or "weekly" in q_lower or "past 7 days" in q_lower:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        weekly = [c for c in candidates if (c.get("uploaded_at") or "") >= cutoff]
        strong_weekly = sum(1 for c in weekly if c.get("verdict") == "Strong Fit")
        return (
            f"You screened {len(weekly)} resume(s) in the last 7 days "
            f"({strong_weekly} Strong Fit), out of {len(candidates)} total resumes."
        )

    # Intent 5: Average match score
    if "average" in q_lower or "avg" in q_lower or "mean score" in q_lower:
        avg = round(sum(float(c.get("match_score", 0)) for c in candidates) / len(candidates), 1)
        highest = max(candidates, key=lambda c: float(c.get("match_score", 0)))
        return (
            f"The average match score across {len(candidates)} candidate(s) is {avg}%. "
            f"Highest scorer is {highest['candidate_name']} at {highest['match_score']}% ({highest['job_title']})."
        )

    # Intent 6: Strong / Potential / Weak fits
    if "strong fit" in q_lower or "strong candidates" in q_lower:
        strong = [c for c in candidates if c.get("verdict") == "Strong Fit"]
        if not strong:
            return "There are no Strong Fit candidates (score >= 75) yet."
        strong.sort(key=lambda c: float(c.get("match_score", 0)), reverse=True)
        lines = [f"- {c['candidate_name']} — {c['match_score']}% ({c['job_title']})" for c in strong[:8]]
        return f"Showing {len(strong)} Strong Fit candidate(s):\n" + "\n".join(lines)

    if "potential fit" in q_lower:
        pot = [c for c in candidates if c.get("verdict") == "Potential Fit"]
        if not pot:
            return "No Potential Fit candidates found."
        lines = [f"- {c['candidate_name']} — {c['match_score']}% ({c['job_title']})" for c in pot[:8]]
        return f"Showing {len(pot)} Potential Fit candidate(s):\n" + "\n".join(lines)

    if "weak fit" in q_lower:
        weak = [c for c in candidates if c.get("verdict") == "Weak Fit"]
        if not weak:
            return "No Weak Fit candidates found."
        lines = [f"- {c['candidate_name']} — {c['match_score']}% ({c['job_title']})" for c in weak[:8]]
        return f"Showing {len(weak)} Weak Fit candidate(s):\n" + "\n".join(lines)

    # Intent 7: Jobs overview
    if "job" in q_lower:
        if not jobs:
            return "You have not created any job profiles yet. Visit the Job Profiles page to add one."
        lines = [
            f"- {j['title']} (min {j['min_experience']} yrs; skills: {', '.join(j.get('required_skills', [])[:5])})"
            for j in jobs
        ]
        return f"You have {len(jobs)} active job profile(s):\n" + "\n".join(lines)

    # Intent 8: Summary / Greetings / Help
    if any(word in q_lower for word in ("hello", "hi", "help", "summary", "overview", "stats")):
        strong_cnt = sum(1 for c in candidates if c.get("verdict") == "Strong Fit")
        avg = round(sum(float(c.get("match_score", 0)) for c in candidates) / len(candidates), 1) if candidates else 0
        return (
            f"ResumeRadar Pipeline Overview: {len(candidates)} resumes screened across {len(jobs)} job profile(s), "
            f"{strong_cnt} Strong Fit(s), average score {avg}%.\n"
            "Try asking: 'Show strong fits', 'Who knows Python', 'Top candidates for Cloud Engineer', "
            "'Candidates missing Docker', 'Average score', or 'How many resumes this week'."
        )

    # Friendly fallback
    return (
        "I didn't quite catch that query. Here are examples I understand:\n"
        "- Top candidates for Senior Cloud Engineer\n"
        "- Who knows Python\n"
        "- Candidates missing Kubernetes\n"
        "- Show strong fits\n"
        "- Average score\n"
        "- How many resumes this week"
    )


@app.route("/api/chat", methods=["POST"])
@token_required
def api_chat():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Please enter a question."}), 400
    if len(question) > 500:
        return jsonify({"error": "Question is too long (max 500 characters)."}), 400

    try:
        candidates = fetch_user_candidates(g.user_email)
        jobs_resp = jobs_table.query(
            KeyConditionExpression=Key("user_email").eq(g.user_email)
        )
        jobs = from_decimal(jobs_resp.get("Items", []))

        answer = answer_chat_question(question, candidates, jobs)
        ts = utc_now_iso()

        chatlogs_table.put_item(
            Item={
                "user_email": g.user_email,
                "timestamp": ts,
                "question": question,
                "answer": answer,
            }
        )

        return jsonify({"question": question, "answer": answer, "timestamp": ts}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=chat | error=%s", str(exc))
        return jsonify({"error": "Could not query recruiting data for chat response."}), 500


@app.route("/api/chat/history", methods=["GET"])
@token_required
def api_chat_history():
    try:
        resp = chatlogs_table.query(
            KeyConditionExpression=Key("user_email").eq(g.user_email),
            ScanIndexForward=False,
            Limit=15,
        )
        items = list(reversed(from_decimal(resp.get("Items", []))))
        return jsonify({"messages": items}), 200
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=chat_history | error=%s", str(exc))
        return jsonify({"error": "Could not load chat history."}), 500


# ==============================================================================
# DEMO SEED ENDPOINT (Populates realistic sample jobs & candidates for demos)
# ==============================================================================
@app.route("/api/seed-demo", methods=["POST"])
@token_required
def api_seed_demo():
    now = datetime.now(timezone.utc)
    demo_jobs = [
        {
            "user_email": g.user_email,
            "job_id": "job-demo-cloud",
            "title": "Senior Cloud Engineer",
            "required_skills": ["AWS", "Python", "Docker", "Kubernetes", "Terraform", "DynamoDB", "Linux", "CI/CD"],
            "min_experience": 4.0,
            "created_at": (now - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        {
            "user_email": g.user_email,
            "job_id": "job-demo-fullstack",
            "title": "Full-Stack Developer",
            "required_skills": ["JavaScript", "TypeScript", "React", "Node.js", "PostgreSQL", "REST API", "Git", "Docker"],
            "min_experience": 3.0,
            "created_at": (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        {
            "user_email": g.user_email,
            "job_id": "job-demo-data",
            "title": "Data Analyst",
            "required_skills": ["Python", "SQL", "Pandas", "Tableau", "Power BI", "Statistics", "ETL", "Communication"],
            "min_experience": 2.0,
            "created_at": (now - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    ]

    demo_candidates = [
        {
            "resume_id": "res-demo-01",
            "filename": "Aisha_Patel_Cloud_Resume.pdf",
            "candidate_name": "Aisha Patel",
            "candidate_email": "aisha.patel@example.com",
            "phone": "+1 (415) 555-0192",
            "skills": ["AWS", "EC2", "DynamoDB", "SNS", "IAM", "Python", "Docker", "Kubernetes", "Terraform", "Linux", "CI/CD", "Leadership"],
            "experience_years": 6.5,
            "education": ["Master's Degree", "AWS Certified", "Computer Science / Engineering"],
            "job_id": "job-demo-cloud",
            "job_title": "Senior Cloud Engineer",
            "match_score": 97.5,
            "matched_skills": ["AWS", "Python", "Docker", "Kubernetes", "Terraform", "DynamoDB", "Linux", "CI/CD"],
            "missing_skills": [],
            "verdict": "Strong Fit",
            "days_ago": 1,
        },
        {
            "resume_id": "res-demo-02",
            "filename": "Marcus_Chen_FullStack.docx",
            "candidate_name": "Marcus Chen",
            "candidate_email": "marcus.chen@example.com",
            "phone": "+1 (206) 555-0148",
            "skills": ["JavaScript", "TypeScript", "React", "Node.js", "Express.js", "PostgreSQL", "REST API", "Git", "Docker", "Tailwind CSS"],
            "experience_years": 5.0,
            "education": ["Bachelor's Degree", "Computer Science / Engineering"],
            "job_id": "job-demo-fullstack",
            "job_title": "Full-Stack Developer",
            "match_score": 96.0,
            "matched_skills": ["JavaScript", "TypeScript", "React", "Node.js", "PostgreSQL", "REST API", "Git", "Docker"],
            "missing_skills": [],
            "verdict": "Strong Fit",
            "days_ago": 2,
        },
        {
            "resume_id": "res-demo-03",
            "filename": "Elena_Rodriguez_Data.pdf",
            "candidate_name": "Elena Rodriguez",
            "candidate_email": "elena.rodriguez@example.com",
            "phone": "+1 (512) 555-0173",
            "skills": ["Python", "SQL", "Pandas", "NumPy", "Tableau", "Power BI", "Statistics", "Communication", "Data Visualization"],
            "experience_years": 4.0,
            "education": ["Master's Degree", "Computer Science / Engineering"],
            "job_id": "job-demo-data",
            "job_title": "Data Analyst",
            "match_score": 89.3,
            "matched_skills": ["Python", "SQL", "Pandas", "Tableau", "Power BI", "Statistics", "Communication"],
            "missing_skills": ["ETL"],
            "verdict": "Strong Fit",
            "days_ago": 2,
        },
        {
            "resume_id": "res-demo-04",
            "filename": "David_Kim_DevOps.pdf",
            "candidate_name": "David Kim",
            "candidate_email": "david.kim@example.com",
            "phone": "+1 (650) 555-0119",
            "skills": ["AWS", "EC2", "S3", "Python", "Docker", "Linux", "CI/CD", "GitHub Actions", "Bash"],
            "experience_years": 4.5,
            "education": ["Bachelor's Degree", "AWS Certified"],
            "job_id": "job-demo-cloud",
            "job_title": "Senior Cloud Engineer",
            "match_score": 81.8,
            "matched_skills": ["AWS", "Python", "Docker", "Linux", "CI/CD"],
            "missing_skills": ["Kubernetes", "Terraform", "DynamoDB"],
            "verdict": "Strong Fit",
            "days_ago": 3,
        },
        {
            "resume_id": "res-demo-05",
            "filename": "Priya_Nair_Frontend.docx",
            "candidate_name": "Priya Nair",
            "candidate_email": "priya.nair@example.com",
            "phone": "+1 (312) 555-0164",
            "skills": ["JavaScript", "React", "HTML", "CSS", "REST API", "Git", "Figma", "Agile"],
            "experience_years": 2.5,
            "education": ["Bachelor's Degree"],
            "job_id": "job-demo-fullstack",
            "job_title": "Full-Stack Developer",
            "match_score": 66.7,
            "matched_skills": ["JavaScript", "React", "REST API", "Git"],
            "missing_skills": ["TypeScript", "Node.js", "PostgreSQL", "Docker"],
            "verdict": "Potential Fit",
            "days_ago": 4,
        },
        {
            "resume_id": "res-demo-06",
            "filename": "Jordan_Taylor_BI.pdf",
            "candidate_name": "Jordan Taylor",
            "candidate_email": "jordan.taylor@example.com",
            "phone": "+1 (617) 555-0185",
            "skills": ["SQL", "Power BI", "Statistics", "Communication", "Project Management", "Agile"],
            "experience_years": 3.0,
            "education": ["Bachelor's Degree"],
            "job_id": "job-demo-data",
            "job_title": "Data Analyst",
            "match_score": 61.5,
            "matched_skills": ["SQL", "Power BI", "Statistics", "Communication"],
            "missing_skills": ["Python", "Pandas", "Tableau", "ETL"],
            "verdict": "Potential Fit",
            "days_ago": 5,
        },
        {
            "resume_id": "res-demo-07",
            "filename": "Liam_OConnor_Systems.pdf",
            "candidate_name": "Liam O'Connor",
            "candidate_email": "liam.oconnor@example.com",
            "phone": "+1 (404) 555-0131",
            "skills": ["Linux", "Bash", "Python", "Git", "Networking", "Problem Solving"],
            "experience_years": 2.0,
            "education": ["Associate Degree"],
            "job_id": "job-demo-cloud",
            "job_title": "Senior Cloud Engineer",
            "match_score": 38.5,
            "matched_skills": ["Python", "Linux"],
            "missing_skills": ["AWS", "Docker", "Kubernetes", "Terraform", "DynamoDB", "CI/CD"],
            "verdict": "Weak Fit",
            "days_ago": 6,
        },
        {
            "resume_id": "res-demo-08",
            "filename": "Sofia_Alvarez_JuniorDev.docx",
            "candidate_name": "Sofia Alvarez",
            "candidate_email": "sofia.alvarez@example.com",
            "phone": "+1 (305) 555-0199",
            "skills": ["HTML", "CSS", "JavaScript", "Git", "Teamwork", "Communication"],
            "experience_years": 1.0,
            "education": ["Bachelor's Degree"],
            "job_id": "job-demo-fullstack",
            "job_title": "Full-Stack Developer",
            "match_score": 35.2,
            "matched_skills": ["JavaScript", "Git"],
            "missing_skills": ["TypeScript", "React", "Node.js", "PostgreSQL", "REST API", "Docker"],
            "verdict": "Weak Fit",
            "days_ago": 9,
        },
    ]

    try:
        for job in demo_jobs:
            jobs_table.put_item(Item=to_decimal(job))

        for c in demo_candidates:
            uploaded_at = (now - timedelta(days=c["days_ago"])).strftime("%Y-%m-%dT%H:%M:%SZ")
            item = {
                "user_email": g.user_email,
                "resume_id": c["resume_id"],
                "filename": c["filename"],
                "candidate_name": c["candidate_name"],
                "candidate_email": c["candidate_email"],
                "phone": c["phone"],
                "skills": c["skills"],
                "experience_years": c["experience_years"],
                "education": c["education"],
                "summary": build_candidate_summary(
                    c["candidate_name"],
                    c["experience_years"],
                    c["skills"],
                    c["education"],
                    c["job_title"],
                    c["match_score"],
                ),
                "job_id": c["job_id"],
                "job_title": c["job_title"],
                "match_score": c["match_score"],
                "matched_skills": c["matched_skills"],
                "missing_skills": c["missing_skills"],
                "verdict": c["verdict"],
                "uploaded_at": uploaded_at,
                "status": "Parsed",
            }
            candidates_table.put_item(Item=to_decimal(item))

        logger.info("DEMO_SEEDED | user=%s | jobs=%d | candidates=%d", g.user_email, len(demo_jobs), len(demo_candidates))
        return jsonify({
            "message": "Demo data loaded successfully (3 job profiles and 8 candidates).",
            "jobs_added": len(demo_jobs),
            "candidates_added": len(demo_candidates),
        }), 201
    except (BotoCoreError, ClientError) as exc:
        logger.error("DYNAMODB_ERROR | action=seed_demo | error=%s", str(exc))
        return jsonify({"error": "Failed to populate demo data into DynamoDB."}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    logger.info("STARTING_SERVER | app=ResumeRadar | region=%s | port=%d", AWS_REGION, port)
    app.run(host="0.0.0.0", port=port, debug=False)
