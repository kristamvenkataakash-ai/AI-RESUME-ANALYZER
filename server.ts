/**
 * ResumeRadar Live Preview Server (Express + TypeScript)
 * ------------------------------------------------------
 * Serves the exact self-contained HTML templates from /resumeradar/templates/
 * and mirrors every /api/* endpoint of /resumeradar/app.py so the full
 * application can be tested interactively in preview without AWS credentials.
 */

import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import express from 'express';
import type { Request, Response, NextFunction } from 'express';
import JSZip from 'jszip';
import multer from 'multer';

const PORT = Number(process.env.PORT || 3000);
const AWS_REGION = process.env.AWS_REGION || 'us-east-1';
const SNS_TOPIC_ARN = process.env.SNS_TOPIC_ARN || '';
const JWT_SECRET = process.env.JWT_SECRET || crypto.randomBytes(32).toString('hex');
const JWT_EXPIRY_SECONDS = 2 * 60 * 60; // 2 hours
const MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024; // 5 MB

const TEMPLATES_DIR = path.resolve(process.cwd(), 'resumeradar', 'templates');

// =============================================================================
// IN-MEMORY DATA STORES (Mirrors the 4 DynamoDB tables in resumeradar/app.py)
// =============================================================================
interface UserRecord {
  email: string;
  user_id: string;
  name: string;
  company: string;
  password_hash: string;
  created_at: string;
}

interface JobProfile {
  user_email: string;
  job_id: string;
  title: string;
  required_skills: string[];
  min_experience: number;
  created_at: string;
}

interface CandidateRecord {
  user_email: string;
  resume_id: string;
  filename: string;
  candidate_name: string;
  candidate_email: string;
  phone: string;
  skills: string[];
  experience_years: number;
  education: string[];
  summary: string;
  job_id: string;
  job_title: string;
  match_score: number;
  matched_skills: string[];
  missing_skills: string[];
  verdict: string;
  uploaded_at: string;
  status: string;
  sns_alert_sent?: boolean;
}

interface ChatLog {
  user_email: string;
  timestamp: string;
  question: string;
  answer: string;
}

const usersTable = new Map<string, UserRecord>();
const jobsTable = new Map<string, JobProfile[]>();
const candidatesTable = new Map<string, CandidateRecord[]>();
const chatLogsTable = new Map<string, ChatLog[]>();

// =============================================================================
// 165+ SKILLS DICTIONARY (Matches resumeradar/app.py)
// =============================================================================
const SKILLS_DICTIONARY = [
  'Python', 'JavaScript', 'TypeScript', 'Java', 'C', 'C++', 'C#', 'Go', 'Rust',
  'Ruby', 'PHP', 'Swift', 'Kotlin', 'Scala', 'R', 'MATLAB', 'Perl', 'Dart',
  'SQL', 'PL/SQL', 'Bash', 'Shell Scripting', 'PowerShell', 'HTML', 'CSS',
  'SASS', 'LESS', 'GraphQL', 'Solidity', 'Objective-C', 'Groovy', 'Elixir',
  'React', 'Next.js', 'Vue.js', 'Angular', 'Svelte', 'jQuery', 'Bootstrap',
  'Tailwind CSS', 'Redux', 'Webpack', 'Vite', 'REST API', 'WebSockets',
  'Responsive Design', 'Accessibility', 'Figma', 'UI/UX', 'Adobe XD',
  'Flask', 'Django', 'FastAPI', 'Node.js', 'Express.js', 'NestJS',
  'Spring Boot', 'Spring', '.NET', 'ASP.NET', 'Ruby on Rails', 'Laravel',
  'Microservices', 'gRPC', 'OAuth', 'JWT', 'Gunicorn', 'Nginx', 'Apache',
  'AWS', 'EC2', 'S3', 'DynamoDB', 'Lambda', 'RDS', 'SNS', 'SQS', 'IAM',
  'CloudWatch', 'CloudFormation', 'API Gateway', 'ECS', 'EKS', 'VPC',
  'Route 53', 'CloudFront', 'Step Functions', 'Cognito', 'Azure', 'GCP',
  'Google Cloud', 'Serverless', 'Terraform', 'Ansible', 'Pulumi',
  'Docker', 'Kubernetes', 'Jenkins', 'GitHub Actions', 'GitLab CI', 'CI/CD',
  'Git', 'Linux', 'Ubuntu', 'Amazon Linux', 'Prometheus', 'Grafana',
  'Datadog', 'ELK Stack', 'Helm', 'ArgoCD', 'DevOps', 'Site Reliability',
  'PostgreSQL', 'MySQL', 'MongoDB', 'Redis', 'SQLite', 'Oracle',
  'SQL Server', 'Cassandra', 'Elasticsearch', 'Firebase', 'Supabase',
  'Snowflake', 'BigQuery', 'Redshift', 'Data Modeling', 'ETL',
  'Machine Learning', 'Deep Learning', 'Natural Language Processing', 'NLP',
  'Computer Vision', 'TensorFlow', 'PyTorch', 'Scikit-learn', 'Pandas',
  'NumPy', 'Matplotlib', 'Seaborn', 'Power BI', 'Tableau', 'Apache Spark',
  'Hadoop', 'Kafka', 'Airflow', 'Data Analysis', 'Data Visualization',
  'Statistics', 'A/B Testing', 'Generative AI', 'LLMs', 'LangChain',
  'React Native', 'Flutter', 'Android', 'iOS', 'Cybersecurity', 'Penetration Testing',
  'OWASP', 'SOC 2', 'Network Security', 'Unit Testing', 'Pytest', 'Jest',
  'Selenium', 'Cypress', 'Playwright', 'Postman', 'Swagger', 'QA Automation',
  'Agile', 'Scrum', 'Kanban', 'Jira', 'Confluence', 'Project Management',
  'Product Management', 'System Design', 'Technical Writing', 'Leadership',
  'Communication', 'Problem Solving', 'Teamwork', 'Collaboration',
  'Critical Thinking', 'Time Management', 'Stakeholder Management',
  'Mentoring', 'Presentation', 'Strategic Planning', 'Adaptability',
  'Analytical Thinking', 'Customer Focus', 'Conflict Resolution',
];

function escapeRegex(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

const SKILL_PATTERNS = SKILLS_DICTIONARY.map((skill) => ({
  skill,
  regex: new RegExp(`(?<![A-Za-z0-9_])${escapeRegex(skill)}(?![A-Za-z0-9_])`, 'i'),
}));

const EDUCATION_PATTERNS: Array<[string, RegExp]> = [
  ['PhD', /\b(ph\.?d\.?|doctorate|doctor of philosophy)\b/i],
  ["Master's Degree", /\b(m\.?s\.?|m\.?sc\.?|m\.?tech\.?|m\.?e\.?|mba|master(?:'s)?)\b/i],
  ["Bachelor's Degree", /\b(b\.?s\.?|b\.?sc\.?|b\.?tech\.?|b\.?e\.?|b\.?a\.?|bachelor(?:'s)?)\b/i],
  ['Associate Degree', /\b(a\.?s\.?|a\.?a\.?|associate(?:'s)?\s+degree)\b/i],
  ['AWS Certified', /\b(aws\s+certified|solutions\s+architect|cloud\s+practitioner|sysops|developer\s+associate)\b/i],
  ['Cloud / Tech Certification', /\b(certified|azure\s+fundamentals|cka|ckad|pmp|scrum\s+master|comptia|cissp)\b/i],
  ['Computer Science / Engineering', /\b(computer\s+science|software\s+engineering|information\s+technology|data\s+science|electrical\s+engineering)\b/i],
];

const IMPACT_KEYWORDS = [
  'architected', 'led', 'designed', 'deployed', 'optimized', 'scaled',
  'automated', 'built', 'managed', 'developed', 'implemented', 'improved',
  'reduced', 'increased', 'delivered', 'mentored', 'engineered',
];

// =============================================================================
// CRYPTO HELPERS (scrypt Password Hashing + HS256 JWT)
// =============================================================================
function utcNowIso(): string {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function hashPassword(password: string): string {
  const salt = crypto.randomBytes(16).toString('hex');
  const derived = crypto.scryptSync(password, salt, 64).toString('hex');
  return `${salt}:${derived}`;
}

function verifyPassword(password: string, stored: string): boolean {
  const [salt, keyHex] = stored.split(':');
  if (!salt || !keyHex) return false;
  const derived = crypto.scryptSync(password, salt, 64);
  const keyBuf = Buffer.from(keyHex, 'hex');
  if (derived.length !== keyBuf.length) return false;
  return crypto.timingSafeEqual(derived, keyBuf);
}

function base64UrlEncode(input: Buffer | string): string {
  return Buffer.from(input)
    .toString('base64')
    .replace(/=/g, '')
    .replace(/\+/g, '-')
    .replace(/\//g, '_');
}

function base64UrlDecode(input: string): string {
  const pad = input.length % 4 === 0 ? '' : '='.repeat(4 - (input.length % 4));
  return Buffer.from(input.replace(/-/g, '+').replace(/_/g, '/') + pad, 'base64').toString('utf8');
}

interface JwtPayload {
  sub: string;
  name: string;
  company: string;
  iat: number;
  exp: number;
}

function signJwt(email: string, name: string, company: string): string {
  const now = Math.floor(Date.now() / 1000);
  const header = base64UrlEncode(JSON.stringify({ alg: 'HS256', typ: 'JWT' }));
  const payload = base64UrlEncode(
    JSON.stringify({ sub: email, name, company, iat: now, exp: now + JWT_EXPIRY_SECONDS })
  );
  const sig = crypto
    .createHmac('sha256', JWT_SECRET)
    .update(`${header}.${payload}`)
    .digest();
  return `${header}.${payload}.${base64UrlEncode(sig)}`;
}

function verifyJwt(token: string): JwtPayload | null {
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  const [header, payload, sig] = parts;
  const expected = base64UrlEncode(
    crypto.createHmac('sha256', JWT_SECRET).update(`${header}.${payload}`).digest()
  );
  const sigBuf = Buffer.from(sig);
  const expBuf = Buffer.from(expected);
  if (sigBuf.length !== expBuf.length || !crypto.timingSafeEqual(sigBuf, expBuf)) {
    return null;
  }
  try {
    const parsed = JSON.parse(base64UrlDecode(payload)) as JwtPayload;
    if (!parsed.exp || parsed.exp < Math.floor(Date.now() / 1000)) return null;
    return parsed;
  } catch {
    return null;
  }
}

interface AuthRequest extends Request {
  userEmail?: string;
  userName?: string;
  userCompany?: string;
}

function requireAuth(req: AuthRequest, res: Response, next: NextFunction): void {
  const authHeader = req.headers.authorization || '';
  if (!authHeader.startsWith('Bearer ')) {
    res.status(401).json({ error: 'Authorization token is missing. Please log in.' });
    return;
  }
  const token = authHeader.slice(7).trim();
  const payload = verifyJwt(token);
  if (!payload) {
    res.status(401).json({ error: 'Session expired or invalid token. Please log in again.' });
    return;
  }
  req.userEmail = payload.sub;
  req.userName = payload.name;
  req.userCompany = payload.company;
  next();
}

function isValidEmail(email: string): boolean {
  return /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/.test(email);
}

function logSnsPreview(subject: string, message: string): void {
  console.log(
    `${utcNowIso()} | INFO | ResumeRadar | SNS_PREVIEW | topic=${SNS_TOPIC_ARN || 'preview-mode'} | subject=${subject} | preview=${message.slice(0, 120).replace(/\n/g, ' ')}`
  );
}

// =============================================================================
// IN-MEMORY PDF & DOCX TEXT EXTRACTION + SCORING ENGINE
// =============================================================================
function extractPdfTextFromBuffer(buf: Buffer): string {
  const chunks: string[] = [];
  const rawLatin = buf.toString('latin1');

  const extractOperators = (text: string) => {
    const parenRegex = /\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj/g;
    let m: RegExpExecArray | null;
    while ((m = parenRegex.exec(text)) !== null) {
      chunks.push(m[1].replace(/\\([()\\])/g, '$1').replace(/\\n/g, '\n'));
    }
    const arrayRegex = /\[([^\]]+)\]\s*TJ/g;
    while ((m = arrayRegex.exec(text)) !== null) {
      const inner = m[1];
      const strRegex = /\(([^()\\]*(?:\\.[^()\\]*)*)\)/g;
      let sm: RegExpExecArray | null;
      const lineParts: string[] = [];
      while ((sm = strRegex.exec(inner)) !== null) {
        lineParts.push(sm[1].replace(/\\([()\\])/g, '$1'));
      }
      if (lineParts.length) chunks.push(lineParts.join(''));
    }
  };

  // Decompress FlateDecode streams
  const streamRegex = /stream\r?\n([\s\S]*?)\r?\nendstream/g;
  let match: RegExpExecArray | null;
  while ((match = streamRegex.exec(rawLatin)) !== null) {
    const streamBytes = Buffer.from(match[1], 'latin1');
    try {
      const inflated = zlib.inflateSync(streamBytes).toString('latin1');
      extractOperators(inflated);
    } catch {
      extractOperators(match[1]);
    }
  }

  if (chunks.length === 0) {
    extractOperators(rawLatin);
  }
  if (chunks.length === 0) {
    // Readable ASCII fallback for simple/uncompressed PDFs
    const readable = rawLatin.match(/[A-Za-z0-9@.+_\-,:/ ]{5,}/g) || [];
    return readable.join('\n');
  }
  return chunks.join('\n');
}

async function extractDocxTextFromBuffer(buf: Buffer): Promise<string> {
  const zip = await JSZip.loadAsync(buf);
  const docFile = zip.file('word/document.xml');
  if (!docFile) return '';
  const xml = await docFile.async('string');
  return xml
    .replace(/<\/w:p>/g, '\n')
    .replace(/<\/w:tc>/g, ' | ')
    .replace(/<[^>]+>/g, '')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'");
}

function extractCandidateName(text: string, filename: string): string {
  const skip = new Set([
    'resume', 'curriculum', 'vitae', 'cv', 'profile', 'summary',
    'contact', 'experience', 'education', 'skills', 'objective',
  ]);
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  for (const line of lines.slice(0, 8)) {
    if (line.includes('@') || line.toLowerCase().includes('http') || (line.match(/\d/g) || []).length > 2) {
      continue;
    }
    const cleaned = line.replace(/[^A-Za-z\s.\-']/g, '').trim();
    const words = cleaned.split(/\s+/).filter(Boolean);
    if (words.length >= 2 && words.length <= 4 && !words.some((w) => skip.has(w.toLowerCase()))) {
      return words.map((w) => (w === w.toUpperCase() ? w[0] + w.slice(1).toLowerCase() : w)).join(' ');
    }
  }
  const stem = path.basename(filename, path.extname(filename))
    .replace(/[_\-]+/g, ' ')
    .replace(/\b(resume|cv|final|updated|202\d)\b/gi, '')
    .trim();
  return stem ? stem.replace(/\b\w/g, (c) => c.toUpperCase()) : 'Unknown Candidate';
}

function extractExperienceYears(text: string): number {
  const values: number[] = [];
  const expRegex = /(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:professional\s+|industry\s+|relevant\s+|work\s+)?(?:experience|exp)?/gi;
  let m: RegExpExecArray | null;
  while ((m = expRegex.exec(text)) !== null) {
    const v = parseFloat(m[1]);
    if (v >= 0 && v <= 45) values.push(v);
  }
  const currentYear = new Date().getUTCFullYear();
  const rangeRegex = /\b(19[89]\d|20[0-2]\d)\s*(?:-|–|—|to)\s*(present|current|now|19[89]\d|20[0-2]\d)\b/gi;
  const spans: Array<[number, number]> = [];
  while ((m = rangeRegex.exec(text)) !== null) {
    const s = parseInt(m[1], 10);
    const eRaw = m[2].toLowerCase();
    const e = ['present', 'current', 'now'].includes(eRaw) ? currentYear : parseInt(eRaw, 10);
    if (s >= 1985 && s <= e && e <= currentYear + 1 && e - s <= 40) {
      spans.push([s, e]);
    }
  }
  if (spans.length) {
    const earliest = Math.min(...spans.map((x) => x[0]));
    const latest = Math.max(...spans.map((x) => x[1]));
    values.push(Math.min(latest - earliest, 35));
  }
  return values.length ? Math.round(Math.max(...values) * 10) / 10 : 0;
}

function buildSummary(name: string, exp: number, skills: string[], education: string[], jobTitle: string, score: number): string {
  const expStr = exp > 0 ? `${exp} years of experience` : 'entry-level / unspecified experience';
  const topSkills = skills.slice(0, 5).join(', ') || 'general technical background';
  const eduStr = education[0] && education[0] !== 'Not Specified' ? education[0] : 'unspecified degree';
  return `${name} brings ${expStr} with core capabilities in ${topSkills}. Education profile indicates ${eduStr}. Scored ${score.toFixed(1)}/100 against the ${jobTitle} profile.`;
}

function scoreCandidate(
  extracted: { raw_text: string; skills: string[]; experience_years: number; education: string[] },
  job: JobProfile
) {
  const reqSkills = (job.required_skills || []).map((s) => s.trim()).filter(Boolean);
  const candLower = new Set(extracted.skills.map((s) => s.toLowerCase()));
  const matched: string[] = [];
  const missing: string[] = [];

  for (const req of reqSkills) {
    const rx = new RegExp(`(?<![A-Za-z0-9_])${escapeRegex(req)}(?![A-Za-z0-9_])`, 'i');
    if (candLower.has(req.toLowerCase()) || rx.test(extracted.raw_text)) {
      matched.push(req);
    } else {
      missing.push(req);
    }
  }

  const skillsScore = reqSkills.length ? (matched.length / reqSkills.length) * 70 : Math.min(extracted.skills.length * 7, 70);
  const minExp = Number(job.min_experience || 0);
  const expScore = minExp <= 0 ? 20 : Math.min(extracted.experience_years / minExp, 1) * 20;

  let eduPts = 0;
  if (extracted.education.includes('PhD') || extracted.education.includes("Master's Degree")) eduPts += 5;
  else if (extracted.education.includes("Bachelor's Degree")) eduPts += 4;
  else if (extracted.education.includes('Associate Degree')) eduPts += 3;
  if (extracted.education.includes('AWS Certified') || extracted.education.includes('Cloud / Tech Certification')) eduPts += 2;

  const lowerText = extracted.raw_text.toLowerCase();
  const impactHits = IMPACT_KEYWORDS.filter((kw) => lowerText.includes(kw)).length;
  const eduKwScore = Math.min(eduPts + Math.min(impactHits * 0.75, 4), 10);

  const total = Math.round(Math.min(Math.max(skillsScore + expScore + eduKwScore, 0), 100) * 10) / 10;
  const verdict = total >= 75 ? 'Strong Fit' : total >= 50 ? 'Potential Fit' : 'Weak Fit';

  return { match_score: total, matched_skills: matched, missing_skills: missing, verdict };
}

function answerChatQuestion(question: string, candidates: CandidateRecord[], jobs: JobProfile[]): string {
  const qLower = question.trim().toLowerCase();
  if (!candidates.length && !['help', 'job', 'hello', 'hi'].some((k) => qLower.includes(k))) {
    return "You haven't uploaded any resumes yet. Go to Upload Resumes or click 'Load Demo Data' on the dashboard to test candidate screening right away.";
  }

  const topMatch = qLower.match(/(?:top|best|highest)\s+candidates?(?:\s+for\s+(.+))?/);
  if (topMatch) {
    const jobFilter = (topMatch[1] || '').replace(/[?.!]+$/, '').trim();
    const pool = jobFilter
      ? candidates.filter((c) => c.job_title.toLowerCase().includes(jobFilter))
      : candidates;
    if (!pool.length) {
      return `I couldn't find any candidates screened for '${jobFilter}'. Try checking your active job titles.`;
    }
    const ranked = [...pool].sort((a, b) => b.match_score - a.match_score).slice(0, 5);
    const lines = ranked.map((c, i) => `${i + 1}. ${c.candidate_name} — ${c.match_score}% (${c.verdict}, ${c.job_title})`);
    return (jobFilter ? `Top candidates for '${jobFilter}':\n` : 'Top candidates overall:\n') + lines.join('\n');
  }

  const missingMatch = qLower.match(/(?:candidates?\s+missing|who\s+(?:is|are)\s+missing|missing\s+skill|lacking)\s+(.+)/);
  if (missingMatch) {
    const sk = missingMatch[1].replace(/[?.!]+$/, '').trim();
    const matches = candidates
      .filter((c) => c.missing_skills.some((s) => s.toLowerCase().includes(sk)))
      .sort((a, b) => b.match_score - a.match_score);
    if (!matches.length) return `No candidates are currently flagged as missing '${sk}'.`;
    return `Found ${matches.length} candidate(s) missing '${sk}':\n` +
      matches.slice(0, 8).map((c) => `- ${c.candidate_name} (${c.match_score}%, ${c.job_title})`).join('\n');
  }

  const skillMatch = qLower.match(/(?:who\s+knows|who\s+has|candidates?\s+with|find\s+candidates?\s+with|skills?\s+in)\s+(.+)/);
  if (skillMatch) {
    const sk = skillMatch[1].replace(/[?.!]+$/, '').trim();
    const matches = candidates
      .filter((c) => c.skills.some((s) => s.toLowerCase().includes(sk)))
      .sort((a, b) => b.match_score - a.match_score);
    if (!matches.length) return `No screened candidates currently list '${sk}' on their resume.`;
    return `Found ${matches.length} candidate(s) with '${sk}':\n` +
      matches.slice(0, 8).map((c) => `- ${c.candidate_name} (${c.match_score}%, ${c.experience_years} yrs, ${c.job_title})`).join('\n');
  }

  if (qLower.includes('this week') || qLower.includes('weekly') || qLower.includes('past 7 days')) {
    const cutoff = new Date(Date.now() - 7 * 86400 * 1000).toISOString();
    const weekly = candidates.filter((c) => c.uploaded_at >= cutoff);
    const strongWeekly = weekly.filter((c) => c.verdict === 'Strong Fit').length;
    return `You screened ${weekly.length} resume(s) in the last 7 days (${strongWeekly} Strong Fit), out of ${candidates.length} total resumes.`;
  }

  if (qLower.includes('average') || qLower.includes('avg') || qLower.includes('mean score')) {
    const avg = Math.round((candidates.reduce((acc, c) => acc + c.match_score, 0) / candidates.length) * 10) / 10;
    const highest = [...candidates].sort((a, b) => b.match_score - a.match_score)[0];
    return `The average match score across ${candidates.length} candidate(s) is ${avg}%. Highest scorer is ${highest.candidate_name} at ${highest.match_score}% (${highest.job_title}).`;
  }

  if (qLower.includes('strong fit') || qLower.includes('strong candidates')) {
    const strong = candidates.filter((c) => c.verdict === 'Strong Fit').sort((a, b) => b.match_score - a.match_score);
    if (!strong.length) return 'There are no Strong Fit candidates (score >= 75) yet.';
    return `Showing ${strong.length} Strong Fit candidate(s):\n` +
      strong.slice(0, 8).map((c) => `- ${c.candidate_name} — ${c.match_score}% (${c.job_title})`).join('\n');
  }

  if (qLower.includes('potential fit')) {
    const pot = candidates.filter((c) => c.verdict === 'Potential Fit');
    if (!pot.length) return 'No Potential Fit candidates found.';
    return `Showing ${pot.length} Potential Fit candidate(s):\n` +
      pot.slice(0, 8).map((c) => `- ${c.candidate_name} — ${c.match_score}% (${c.job_title})`).join('\n');
  }

  if (qLower.includes('weak fit')) {
    const weak = candidates.filter((c) => c.verdict === 'Weak Fit');
    if (!weak.length) return 'No Weak Fit candidates found.';
    return `Showing ${weak.length} Weak Fit candidate(s):\n` +
      weak.slice(0, 8).map((c) => `- ${c.candidate_name} — ${c.match_score}% (${c.job_title})`).join('\n');
  }

  if (qLower.includes('job')) {
    if (!jobs.length) return 'You have not created any job profiles yet. Visit Job Profiles to add one.';
    return `You have ${jobs.length} active job profile(s):\n` +
      jobs.map((j) => `- ${j.title} (min ${j.min_experience} yrs; skills: ${j.required_skills.slice(0, 5).join(', ')})`).join('\n');
  }

  if (['hello', 'hi', 'help', 'summary', 'overview', 'stats'].some((w) => qLower.includes(w))) {
    const strong = candidates.filter((c) => c.verdict === 'Strong Fit').length;
    const avg = candidates.length
      ? Math.round((candidates.reduce((a, c) => a + c.match_score, 0) / candidates.length) * 10) / 10
      : 0;
    return `ResumeRadar Pipeline Overview: ${candidates.length} resumes screened across ${jobs.length} job profile(s), ${strong} Strong Fit(s), average score ${avg}%.\nTry asking: 'Show strong fits', 'Who knows Python', 'Top candidates for Cloud Engineer', 'Candidates missing Docker', 'Average score', or 'How many resumes this week'.`;
  }

  return (
    "I didn't quite catch that query. Here are examples I understand:\n" +
    '- Top candidates for Senior Cloud Engineer\n' +
    '- Who knows Python\n' +
    '- Candidates missing Kubernetes\n' +
    '- Show strong fits\n' +
    '- Average score\n' +
    '- How many resumes this week'
  );
}

// =============================================================================
// EXPRESS APPLICATION & ROUTES
// =============================================================================
const app = express();
app.use(express.json({ limit: '1mb' }));

const upload = multer({
  storage: multer.memoryStorage(),
  limits: { fileSize: MAX_FILE_SIZE_BYTES, files: 10 },
});

// Request Logging Middleware
app.use((req, res, next) => {
  const start = Date.now();
  res.on('finish', () => {
    console.log(
      `${utcNowIso()} | INFO | ResumeRadar | HTTP_REQUEST | method=${req.method} | path=${req.path} | status=${res.statusCode} | duration_ms=${Date.now() - start}`
    );
  });
  next();
});

// Safe Template Sender (strict allowlist)
function sendTemplate(templateFilename: string) {
  const resolved = path.resolve(TEMPLATES_DIR, templateFilename);
  return (_req: Request, res: Response) => {
    if (!resolved.startsWith(TEMPLATES_DIR + path.sep) || !fs.existsSync(resolved)) {
      res.status(404).send('Template not found');
      return;
    }
    res.sendFile(resolved);
  };
}

// Page Routes serving exact /resumeradar/templates/*.html files
app.get('/', sendTemplate('index.html'));
app.get('/register', sendTemplate('register.html'));
app.get('/login', sendTemplate('login.html'));
app.get('/dashboard', sendTemplate('dashboard.html'));
app.get('/upload', sendTemplate('upload.html'));
app.get('/candidates', sendTemplate('candidates.html'));
app.get('/candidate/:resume_id', sendTemplate('candidate.html'));
app.get('/jobs', sendTemplate('jobs.html'));
app.get('/history', sendTemplate('history.html'));

// Health Check
app.get('/health', (_req, res) => {
  res.json({
    status: 'healthy',
    service: 'ResumeRadar',
    region: AWS_REGION,
    sns_configured: Boolean(SNS_TOPIC_ARN),
    timestamp: utcNowIso(),
  });
});

// Auth Endpoints
app.post('/api/register', (req, res) => {
  const name = String(req.body?.name || '').trim();
  const email = String(req.body?.email || '').trim().toLowerCase();
  const company = String(req.body?.company || '').trim();
  const password = String(req.body?.password || '');

  if (name.length < 2) return res.status(400).json({ error: 'Please enter your full name (at least 2 characters).' });
  if (!isValidEmail(email)) return res.status(400).json({ error: 'Please enter a valid work email address.' });
  if (company.length < 2) return res.status(400).json({ error: 'Please enter your company or organization name.' });
  if (password.length < 8) return res.status(400).json({ error: 'Password must be at least 8 characters long.' });
  if (usersTable.has(email)) return res.status(409).json({ error: 'An account with this email already exists.' });

  const user: UserRecord = {
    email,
    user_id: crypto.randomUUID(),
    name,
    company,
    password_hash: hashPassword(password),
    created_at: utcNowIso(),
  };
  usersTable.set(email, user);
  logSnsPreview('Welcome to ResumeRadar', `Welcome ${name} (${company}) to ResumeRadar.`);

  const token = signJwt(email, name, company);
  return res.status(201).json({
    message: 'Registration successful.',
    token,
    user: { user_id: user.user_id, name, email, company, created_at: user.created_at },
  });
});

app.post('/api/login', (req, res) => {
  const email = String(req.body?.email || '').trim().toLowerCase();
  const password = String(req.body?.password || '');
  if (!isValidEmail(email) || !password) {
    return res.status(400).json({ error: 'Please enter both email and password.' });
  }
  const user = usersTable.get(email);
  if (!user || !verifyPassword(password, user.password_hash)) {
    return res.status(401).json({ error: 'Invalid email or password.' });
  }
  const token = signJwt(email, user.name, user.company);
  return res.json({
    message: 'Login successful.',
    token,
    user: { user_id: user.user_id, name: user.name, email, company: user.company },
  });
});

app.get('/api/me', requireAuth, (req: AuthRequest, res) => {
  res.json({ email: req.userEmail, name: req.userName, company: req.userCompany });
});

// Job Profiles Endpoints
app.get('/api/jobs', requireAuth, (req: AuthRequest, res) => {
  const jobs = [...(jobsTable.get(req.userEmail!) || [])].sort((a, b) =>
    b.created_at.localeCompare(a.created_at)
  );
  res.json({ jobs });
});

app.post('/api/jobs', requireAuth, (req: AuthRequest, res) => {
  const title = String(req.body?.title || '').trim();
  const rawSkills = req.body?.required_skills;
  const minExp = Number(req.body?.min_experience ?? 0);

  if (title.length < 2) return res.status(400).json({ error: 'Job title must be at least 2 characters.' });

  let requiredSkills: string[] = [];
  if (typeof rawSkills === 'string') {
    requiredSkills = rawSkills.split(',').map((s) => s.trim()).filter(Boolean);
  } else if (Array.isArray(rawSkills)) {
    requiredSkills = rawSkills.map((s) => String(s).trim()).filter(Boolean);
  }
  if (!requiredSkills.length) {
    return res.status(400).json({ error: 'Please provide at least one required skill (comma-separated).' });
  }
  if (Number.isNaN(minExp) || minExp < 0 || minExp > 40) {
    return res.status(400).json({ error: 'Minimum experience must be between 0 and 40 years.' });
  }

  const job: JobProfile = {
    user_email: req.userEmail!,
    job_id: `job-${crypto.randomBytes(5).toString('hex')}`,
    title,
    required_skills: requiredSkills,
    min_experience: minExp,
    created_at: utcNowIso(),
  };

  const existing = jobsTable.get(req.userEmail!) || [];
  existing.push(job);
  jobsTable.set(req.userEmail!, existing);
  return res.status(201).json({ message: 'Job profile created.', job });
});

app.delete('/api/jobs/:job_id', requireAuth, (req: AuthRequest, res) => {
  const existing = jobsTable.get(req.userEmail!) || [];
  jobsTable.set(
    req.userEmail!,
    existing.filter((j) => j.job_id !== req.params.job_id)
  );
  res.json({ message: 'Job profile deleted.' });
});

// Resume Upload & Parsing Endpoint
app.post('/api/upload', requireAuth, upload.array('files', 10), async (req: AuthRequest, res) => {
  const jobId = String(req.body?.job_id || '').trim();
  if (!jobId) return res.status(400).json({ error: 'Please select a target job profile before uploading.' });

  const job = (jobsTable.get(req.userEmail!) || []).find((j) => j.job_id === jobId);
  if (!job) return res.status(404).json({ error: 'Selected job profile was not found.' });

  const files = (req.files as Express.Multer.File[]) || [];
  if (!files.length) return res.status(400).json({ error: 'No resume files were uploaded.' });

  const results: CandidateRecord[] = [];
  const errors: Array<{ filename: string; error: string }> = [];
  const list = candidatesTable.get(req.userEmail!) || [];

  for (const file of files) {
    const filename = file.originalname || 'resume';
    const ext = path.extname(filename).toLowerCase().replace('.', '');
    if (ext !== 'pdf' && ext !== 'docx') {
      errors.push({ filename, error: 'Unsupported file format. Only PDF and DOCX files are allowed.' });
      continue;
    }
    if (!file.buffer || file.buffer.length === 0) {
      errors.push({ filename, error: 'Uploaded file is empty.' });
      continue;
    }
    if (ext === 'pdf' && !file.buffer.subarray(0, 5).toString('latin1').startsWith('%PDF-')) {
      errors.push({ filename, error: 'Invalid PDF file signature.' });
      continue;
    }
    if (ext === 'docx' && !(file.buffer[0] === 0x50 && file.buffer[1] === 0x4b && file.buffer[2] === 0x03 && file.buffer[3] === 0x04)) {
      errors.push({ filename, error: 'Invalid DOCX archive signature.' });
      continue;
    }

    try {
      const rawText = ext === 'pdf'
        ? extractPdfTextFromBuffer(file.buffer)
        : await extractDocxTextFromBuffer(file.buffer);

      const emailMatch = rawText.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
      const phoneMatch = rawText.match(/(?:\+?\d{1,3}[\s.\-]?)?(?:\(?\d{3}\)?[\s.\-]?)?\d{3}[\s.\-]?\d{4}/);
      const candidateName = extractCandidateName(rawText, filename);
      const skills = SKILL_PATTERNS.filter((p) => p.regex.test(rawText)).map((p) => p.skill).sort();
      const experienceYears = extractExperienceYears(rawText);
      const education = EDUCATION_PATTERNS.filter(([, rx]) => rx.test(rawText)).map(([lbl]) => lbl);
      const eduFinal = education.length ? education : ['Not Specified'];

      const analysis = scoreCandidate(
        { raw_text: rawText, skills, experience_years: experienceYears, education: eduFinal },
        job
      );
      const summary = buildSummary(candidateName, experienceYears, skills, eduFinal, job.title, analysis.match_score);

      const record: CandidateRecord = {
        user_email: req.userEmail!,
        resume_id: `res-${crypto.randomBytes(5).toString('hex')}`,
        filename,
        candidate_name: candidateName,
        candidate_email: emailMatch ? emailMatch[0] : 'Not Found',
        phone: phoneMatch ? phoneMatch[0].trim() : 'Not Found',
        skills,
        experience_years: experienceYears,
        education: eduFinal,
        summary,
        job_id: job.job_id,
        job_title: job.title,
        match_score: analysis.match_score,
        matched_skills: analysis.matched_skills,
        missing_skills: analysis.missing_skills,
        verdict: analysis.verdict,
        uploaded_at: utcNowIso(),
        status: 'Parsed',
        sns_alert_sent: analysis.match_score >= 80,
      };

      list.push(record);
      if (analysis.match_score >= 80) {
        logSnsPreview(`Strong candidate found: ${candidateName} for ${job.title}`, summary);
      }
      results.push(record);
    } catch {
      errors.push({ filename, error: 'Could not parse document text. Ensure the PDF/DOCX is not encrypted.' });
    }
  }

  candidatesTable.set(req.userEmail!, list);
  return res.status(results.length ? 201 : 400).json({
    message: results.length ? `Processed ${results.length} resume(s).` : 'No resumes could be processed.',
    results,
    errors,
  });
});

// Candidates, Dashboard & History Endpoints
app.get('/api/candidates', requireAuth, (req: AuthRequest, res) => {
  let items = [...(candidatesTable.get(req.userEmail!) || [])];
  const search = String(req.query.search || '').trim().toLowerCase();
  const jobId = String(req.query.job_id || '').trim();
  const verdict = String(req.query.verdict || '').trim();
  const sortBy = String(req.query.sort || 'score_desc').trim();

  if (search) {
    items = items.filter(
      (c) =>
        c.candidate_name.toLowerCase().includes(search) ||
        c.candidate_email.toLowerCase().includes(search) ||
        c.job_title.toLowerCase().includes(search) ||
        c.skills.some((s) => s.toLowerCase().includes(search))
    );
  }
  if (jobId) items = items.filter((c) => c.job_id === jobId);
  if (verdict) items = items.filter((c) => c.verdict === verdict);

  if (sortBy === 'score_asc') items.sort((a, b) => a.match_score - b.match_score);
  else if (sortBy === 'date_desc') items.sort((a, b) => b.uploaded_at.localeCompare(a.uploaded_at));
  else if (sortBy === 'name_asc') items.sort((a, b) => a.candidate_name.localeCompare(b.candidate_name));
  else items.sort((a, b) => b.match_score - a.match_score);

  res.json({ candidates: items });
});

app.get('/api/candidates/:resume_id', requireAuth, (req: AuthRequest, res) => {
  const cand = (candidatesTable.get(req.userEmail!) || []).find((c) => c.resume_id === req.params.resume_id);
  if (!cand) return res.status(404).json({ error: 'Candidate report not found.' });
  return res.json({ candidate: cand });
});

app.delete('/api/candidates/:resume_id', requireAuth, (req: AuthRequest, res) => {
  const existing = candidatesTable.get(req.userEmail!) || [];
  candidatesTable.set(
    req.userEmail!,
    existing.filter((c) => c.resume_id !== req.params.resume_id)
  );
  res.json({ message: 'Candidate removed.' });
});

app.post('/api/candidates/:resume_id/notify', requireAuth, (req: AuthRequest, res) => {
  const cand = (candidatesTable.get(req.userEmail!) || []).find((c) => c.resume_id === req.params.resume_id);
  if (!cand) return res.status(404).json({ error: 'Candidate not found.' });
  logSnsPreview(
    `Team Review Request: ${cand.candidate_name} (${cand.match_score}% match)`,
    `Shared by ${req.userName} for ${cand.job_title}`
  );
  return res.json({
    message: `Team notification triggered for ${cand.candidate_name} (connect SNS_TOPIC_ARN in AWS for email delivery).`,
  });
});

app.get('/api/dashboard', requireAuth, (req: AuthRequest, res) => {
  const candidates = [...(candidatesTable.get(req.userEmail!) || [])];
  const jobs = [...(jobsTable.get(req.userEmail!) || [])];

  const totalResumes = candidates.length;
  const strongFits = candidates.filter((c) => c.verdict === 'Strong Fit').length;
  const potentialFits = candidates.filter((c) => c.verdict === 'Potential Fit').length;
  const weakFits = candidates.filter((c) => c.verdict === 'Weak Fit').length;
  const avgScore = totalResumes
    ? Math.round((candidates.reduce((sum, c) => sum + c.match_score, 0) / totalResumes) * 10) / 10
    : 0;

  const weekCutoff = new Date(Date.now() - 7 * 86400 * 1000).toISOString();
  const uploadsThisWeek = candidates.filter((c) => c.uploaded_at >= weekCutoff).length;

  const buckets: Record<string, number> = { '0-39': 0, '40-59': 0, '60-74': 0, '75-89': 0, '90-100': 0 };
  const skillCounts = new Map<string, number>();

  for (const c of candidates) {
    if (c.match_score < 40) buckets['0-39']++;
    else if (c.match_score < 60) buckets['40-59']++;
    else if (c.match_score < 75) buckets['60-74']++;
    else if (c.match_score < 90) buckets['75-89']++;
    else buckets['90-100']++;

    for (const sk of c.skills) {
      skillCounts.set(sk, (skillCounts.get(sk) || 0) + 1);
    }
  }

  const topSkills = [...skillCounts.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10)
    .map(([skill, count]) => ({ skill, count }));

  const recent = [...candidates].sort((a, b) => b.uploaded_at.localeCompare(a.uploaded_at));

  res.json({
    stats: {
      total_resumes: totalResumes,
      strong_fits: strongFits,
      average_score: avgScore,
      uploads_this_week: uploadsThisWeek,
      total_jobs: jobs.length,
    },
    charts: {
      score_distribution: buckets,
      top_skills: topSkills,
      verdict_breakdown: {
        'Strong Fit': strongFits,
        'Potential Fit': potentialFits,
        'Weak Fit': weakFits,
      },
    },
    candidates: recent,
    jobs,
  });
});

app.get('/api/history', requireAuth, (req: AuthRequest, res) => {
  const candidates = [...(candidatesTable.get(req.userEmail!) || [])].sort((a, b) =>
    b.uploaded_at.localeCompare(a.uploaded_at)
  );
  res.json({
    history: candidates.map((c) => ({
      resume_id: c.resume_id,
      filename: c.filename,
      candidate_name: c.candidate_name,
      uploaded_at: c.uploaded_at,
      job_title: c.job_title,
      match_score: c.match_score,
      verdict: c.verdict,
      status: c.status,
    })),
  });
});

// Rule-Based Chatbot Endpoint
app.post('/api/chat', requireAuth, (req: AuthRequest, res) => {
  const question = String(req.body?.question || '').trim();
  if (!question) return res.status(400).json({ error: 'Please enter a question.' });
  if (question.length > 500) return res.status(400).json({ error: 'Question is too long (max 500 characters).' });

  const candidates = candidatesTable.get(req.userEmail!) || [];
  const jobs = jobsTable.get(req.userEmail!) || [];
  const answer = answerChatQuestion(question, candidates, jobs);
  const ts = utcNowIso();

  const logs = chatLogsTable.get(req.userEmail!) || [];
  logs.push({ user_email: req.userEmail!, timestamp: ts, question, answer });
  chatLogsTable.set(req.userEmail!, logs);

  return res.json({ question, answer, timestamp: ts });
});

app.get('/api/chat/history', requireAuth, (req: AuthRequest, res) => {
  const logs = (chatLogsTable.get(req.userEmail!) || []).slice(-15);
  res.json({ messages: logs });
});

// Demo Data Seeder Endpoint
app.post('/api/seed-demo', requireAuth, (req: AuthRequest, res) => {
  const email = req.userEmail!;
  const daysAgo = (n: number) => new Date(Date.now() - n * 86400 * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');

  const demoJobs: JobProfile[] = [
    {
      user_email: email,
      job_id: 'job-demo-cloud',
      title: 'Senior Cloud Engineer',
      required_skills: ['AWS', 'Python', 'Docker', 'Kubernetes', 'Terraform', 'DynamoDB', 'Linux', 'CI/CD'],
      min_experience: 4,
      created_at: daysAgo(9),
    },
    {
      user_email: email,
      job_id: 'job-demo-fullstack',
      title: 'Full-Stack Developer',
      required_skills: ['JavaScript', 'TypeScript', 'React', 'Node.js', 'PostgreSQL', 'REST API', 'Git', 'Docker'],
      min_experience: 3,
      created_at: daysAgo(8),
    },
    {
      user_email: email,
      job_id: 'job-demo-data',
      title: 'Data Analyst',
      required_skills: ['Python', 'SQL', 'Pandas', 'Tableau', 'Power BI', 'Statistics', 'ETL', 'Communication'],
      min_experience: 2,
      created_at: daysAgo(6),
    },
  ];

  const existingJobs = (jobsTable.get(email) || []).filter((j) => !j.job_id.startsWith('job-demo-'));
  jobsTable.set(email, [...existingJobs, ...demoJobs]);

  const demoRaw = [
    {
      resume_id: 'res-demo-01',
      filename: 'Aisha_Patel_Cloud_Resume.pdf',
      candidate_name: 'Aisha Patel',
      candidate_email: 'aisha.patel@example.com',
      phone: '+1 (415) 555-0192',
      skills: ['AWS', 'EC2', 'DynamoDB', 'SNS', 'IAM', 'Python', 'Docker', 'Kubernetes', 'Terraform', 'Linux', 'CI/CD', 'Leadership'],
      experience_years: 6.5,
      education: ["Master's Degree", 'AWS Certified', 'Computer Science / Engineering'],
      job_id: 'job-demo-cloud',
      job_title: 'Senior Cloud Engineer',
      match_score: 97.5,
      matched_skills: ['AWS', 'Python', 'Docker', 'Kubernetes', 'Terraform', 'DynamoDB', 'Linux', 'CI/CD'],
      missing_skills: [],
      verdict: 'Strong Fit',
      days: 1,
    },
    {
      resume_id: 'res-demo-02',
      filename: 'Marcus_Chen_FullStack.docx',
      candidate_name: 'Marcus Chen',
      candidate_email: 'marcus.chen@example.com',
      phone: '+1 (206) 555-0148',
      skills: ['JavaScript', 'TypeScript', 'React', 'Node.js', 'Express.js', 'PostgreSQL', 'REST API', 'Git', 'Docker', 'Tailwind CSS'],
      experience_years: 5,
      education: ["Bachelor's Degree", 'Computer Science / Engineering'],
      job_id: 'job-demo-fullstack',
      job_title: 'Full-Stack Developer',
      match_score: 96.0,
      matched_skills: ['JavaScript', 'TypeScript', 'React', 'Node.js', 'PostgreSQL', 'REST API', 'Git', 'Docker'],
      missing_skills: [],
      verdict: 'Strong Fit',
      days: 2,
    },
    {
      resume_id: 'res-demo-03',
      filename: 'Elena_Rodriguez_Data.pdf',
      candidate_name: 'Elena Rodriguez',
      candidate_email: 'elena.rodriguez@example.com',
      phone: '+1 (512) 555-0173',
      skills: ['Python', 'SQL', 'Pandas', 'NumPy', 'Tableau', 'Power BI', 'Statistics', 'Communication', 'Data Visualization'],
      experience_years: 4,
      education: ["Master's Degree", 'Computer Science / Engineering'],
      job_id: 'job-demo-data',
      job_title: 'Data Analyst',
      match_score: 89.3,
      matched_skills: ['Python', 'SQL', 'Pandas', 'Tableau', 'Power BI', 'Statistics', 'Communication'],
      missing_skills: ['ETL'],
      verdict: 'Strong Fit',
      days: 2,
    },
    {
      resume_id: 'res-demo-04',
      filename: 'David_Kim_DevOps.pdf',
      candidate_name: 'David Kim',
      candidate_email: 'david.kim@example.com',
      phone: '+1 (650) 555-0119',
      skills: ['AWS', 'EC2', 'S3', 'Python', 'Docker', 'Linux', 'CI/CD', 'GitHub Actions', 'Bash'],
      experience_years: 4.5,
      education: ["Bachelor's Degree", 'AWS Certified'],
      job_id: 'job-demo-cloud',
      job_title: 'Senior Cloud Engineer',
      match_score: 81.8,
      matched_skills: ['AWS', 'Python', 'Docker', 'Linux', 'CI/CD'],
      missing_skills: ['Kubernetes', 'Terraform', 'DynamoDB'],
      verdict: 'Strong Fit',
      days: 3,
    },
    {
      resume_id: 'res-demo-05',
      filename: 'Priya_Nair_Frontend.docx',
      candidate_name: 'Priya Nair',
      candidate_email: 'priya.nair@example.com',
      phone: '+1 (312) 555-0164',
      skills: ['JavaScript', 'React', 'HTML', 'CSS', 'REST API', 'Git', 'Figma', 'Agile'],
      experience_years: 2.5,
      education: ["Bachelor's Degree"],
      job_id: 'job-demo-fullstack',
      job_title: 'Full-Stack Developer',
      match_score: 66.7,
      matched_skills: ['JavaScript', 'React', 'REST API', 'Git'],
      missing_skills: ['TypeScript', 'Node.js', 'PostgreSQL', 'Docker'],
      verdict: 'Potential Fit',
      days: 4,
    },
    {
      resume_id: 'res-demo-06',
      filename: 'Jordan_Taylor_BI.pdf',
      candidate_name: 'Jordan Taylor',
      candidate_email: 'jordan.taylor@example.com',
      phone: '+1 (617) 555-0185',
      skills: ['SQL', 'Power BI', 'Statistics', 'Communication', 'Project Management', 'Agile'],
      experience_years: 3,
      education: ["Bachelor's Degree"],
      job_id: 'job-demo-data',
      job_title: 'Data Analyst',
      match_score: 61.5,
      matched_skills: ['SQL', 'Power BI', 'Statistics', 'Communication'],
      missing_skills: ['Python', 'Pandas', 'Tableau', 'ETL'],
      verdict: 'Potential Fit',
      days: 5,
    },
    {
      resume_id: 'res-demo-07',
      filename: 'Liam_OConnor_Systems.pdf',
      candidate_name: "Liam O'Connor",
      candidate_email: 'liam.oconnor@example.com',
      phone: '+1 (404) 555-0131',
      skills: ['Linux', 'Bash', 'Python', 'Git', 'Problem Solving'],
      experience_years: 2,
      education: ['Associate Degree'],
      job_id: 'job-demo-cloud',
      job_title: 'Senior Cloud Engineer',
      match_score: 38.5,
      matched_skills: ['Python', 'Linux'],
      missing_skills: ['AWS', 'Docker', 'Kubernetes', 'Terraform', 'DynamoDB', 'CI/CD'],
      verdict: 'Weak Fit',
      days: 6,
    },
    {
      resume_id: 'res-demo-08',
      filename: 'Sofia_Alvarez_JuniorDev.docx',
      candidate_name: 'Sofia Alvarez',
      candidate_email: 'sofia.alvarez@example.com',
      phone: '+1 (305) 555-0199',
      skills: ['HTML', 'CSS', 'JavaScript', 'Git', 'Teamwork', 'Communication'],
      experience_years: 1,
      education: ["Bachelor's Degree"],
      job_id: 'job-demo-fullstack',
      job_title: 'Full-Stack Developer',
      match_score: 35.2,
      matched_skills: ['JavaScript', 'Git'],
      missing_skills: ['TypeScript', 'React', 'Node.js', 'PostgreSQL', 'REST API', 'Docker'],
      verdict: 'Weak Fit',
      days: 9,
    },
  ];

  const demoCandidates: CandidateRecord[] = demoRaw.map((c) => ({
    user_email: email,
    resume_id: c.resume_id,
    filename: c.filename,
    candidate_name: c.candidate_name,
    candidate_email: c.candidate_email,
    phone: c.phone,
    skills: c.skills,
    experience_years: c.experience_years,
    education: c.education,
    summary: buildSummary(c.candidate_name, c.experience_years, c.skills, c.education, c.job_title, c.match_score),
    job_id: c.job_id,
    job_title: c.job_title,
    match_score: c.match_score,
    matched_skills: c.matched_skills,
    missing_skills: c.missing_skills,
    verdict: c.verdict,
    uploaded_at: daysAgo(c.days),
    status: 'Parsed',
  }));

  const existingCands = (candidatesTable.get(email) || []).filter((c) => !c.resume_id.startsWith('res-demo-'));
  candidatesTable.set(email, [...existingCands, ...demoCandidates]);

  return res.status(201).json({
    message: 'Demo data loaded successfully (3 job profiles and 8 candidates).',
    jobs_added: demoJobs.length,
    candidates_added: demoCandidates.length,
  });
});

// Error Handler (including Multer size errors)
app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  if (err && typeof err === 'object' && 'code' in err && (err as { code?: string }).code === 'LIMIT_FILE_SIZE') {
    res.status(413).json({ error: 'File exceeds the 5 MB size limit.' });
    return;
  }
  console.error(`${utcNowIso()} | ERROR | ResumeRadar |`, err);
  res.status(500).json({ error: 'An unexpected server error occurred.' });
});

app.listen(PORT, '0.0.0.0', () => {
  console.log(`${utcNowIso()} | INFO | ResumeRadar | Preview server listening on http://0.0.0.0:${PORT}`);
});
