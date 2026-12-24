"""
agents/gemini_tools.py
Cover letter generation + markdown job extraction.
Uses LLM fallback chain (Gemini → Groq → Mistral → GLM → Ollama).
"""

import os
import json
import re
from pathlib import Path
from remote_job_core.paths import PROJECT_ROOT
from datetime import datetime
from dotenv import load_dotenv
from tools.font_utils import UnicodePDF
from tools.glm_client import DEFAULT_MODEL as _GLM_DEFAULT_MODEL
from tools.glm_client import resolve_model as _resolve_glm_model

load_dotenv()

# =============================================================================
# LLM SETUP — shared fallback chain (same as resume_generator)
# =============================================================================

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GLM_API_KEY = os.getenv("GLM_API_KEY", "")
# Default + retired-model guard live in tools/glm_client (kept in sync with
# Zhipu's live model IDs).
GLM_MODEL = _resolve_glm_model(os.getenv("GLM_MODEL")) or _GLM_DEFAULT_MODEL
MISTRAL_API_KEY = os.getenv("MISTRAL_API_KEY", "")
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-medium-latest")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1")
OLLAMA_API_KEY = os.getenv("OLLAMA_API_KEY", "")  # required for Ollama Cloud, empty = local server

try:
    from google import genai as _genai_new
    _GENAI_CLIENT = _genai_new.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
    GEMINI_AVAILABLE = _GENAI_CLIENT is not None
    _USE_NEW_GENAI = True
except ImportError:
    _USE_NEW_GENAI = False
    try:
        import google.generativeai as genai
        if GEMINI_API_KEY:
            genai.configure(api_key=GEMINI_API_KEY)
            GEMINI_AVAILABLE = True
        else:
            GEMINI_AVAILABLE = False
    except ImportError:
        GEMINI_AVAILABLE = False

# GLM (fallback 3) is plain HTTP against Zhipu's OpenAI-compatible endpoint.
# The zhipuai SDK is NOT used: it pins pyjwt<2.9.0 while crewai pins
# pyjwt>=2.13.0, and having both makes requirements.txt unsatisfiable.
# See the module docstring of tools/glm_client.py before reintroducing it.
try:
    from tools import glm_client as _glm
    GLM_AVAILABLE = _glm.is_available(GLM_API_KEY)
except ImportError:
    GLM_AVAILABLE = False

try:
    import requests
    OLLAMA_AVAILABLE = True
    MISTRAL_AVAILABLE = bool(MISTRAL_API_KEY)
    GROQ_AVAILABLE = bool(GROQ_API_KEY)
except ImportError:
    OLLAMA_AVAILABLE = False
    MISTRAL_AVAILABLE = False
    GROQ_AVAILABLE = False


def _call_gemini(prompt: str, model_name: str = "gemini-2.5-flash") -> str:
    if not GEMINI_AVAILABLE:
        raise Exception("Gemini not available")
    if _USE_NEW_GENAI:
        response = _GENAI_CLIENT.models.generate_content(model=model_name, contents=prompt)
    else:
        response = genai.GenerativeModel(model_name).generate_content(prompt)
    if response and response.text:
        return response.text.strip()
    raise Exception("Gemini returned empty response")


def _call_glm(prompt: str) -> str:
    """Call GLM over its OpenAI-compatible HTTP endpoint (no zhipuai SDK)."""
    if not GLM_AVAILABLE:
        raise Exception("GLM not available")
    return _glm.call_glm(prompt, api_key=GLM_API_KEY, model=GLM_MODEL)


def _call_mistral(prompt: str) -> str:
    """Call Mistral API (OpenAI-compatible endpoint, no extra dep needed)."""
    if not MISTRAL_AVAILABLE:
        raise Exception("Mistral not available")
    resp = requests.post(
        "https://api.mistral.ai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {MISTRAL_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": MISTRAL_MODEL,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, AttributeError):
        raise Exception(f"Mistral returned unexpected response: {data}")


def _call_groq(prompt: str) -> str:
    """Call Groq API (OpenAI-compatible endpoint, no extra dep needed)."""
    if not GROQ_AVAILABLE:
        raise Exception("Groq not available")
    resp = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": GROQ_MODEL,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, AttributeError):
        raise Exception(f"Groq returned unexpected response: {data}")


def _call_ollama(prompt: str) -> str:
    if not OLLAMA_AVAILABLE:
        raise Exception("Ollama not available")
    headers = {"Authorization": f"Bearer {OLLAMA_API_KEY}"} if OLLAMA_API_KEY else {}
    resp = requests.post(
        f"{OLLAMA_URL}/api/generate",
        headers=headers,
        json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    if data and "response" in data:
        return data["response"].strip()
    raise Exception("Ollama returned empty response")


def generate_with_fallback(prompt: str, task: str = "cover_letter") -> str:
    """Try Gemini → Groq → Mistral → GLM → Ollama. Returns first success."""
    errors = []

    try:
        print(f"  [{task}] Trying Gemini...")
        result = _call_gemini(prompt)
        _record_llm_attempt("Gemini", ok=True)
        return result
    except Exception as e:
        _record_llm_attempt("Gemini", ok=False)
        errors.append(f"Gemini: {e}")
        print(f"  [{task}] Gemini failed: {e}")

    if GROQ_AVAILABLE:
        try:
            print(f"  [{task}] Trying Groq ({GROQ_MODEL})...")
            result = _call_groq(prompt)
            _record_llm_attempt("Groq", ok=True)
            return result
        except Exception as e:
            _record_llm_attempt("Groq", ok=False)
            errors.append(f"Groq: {e}")
            print(f"  [{task}] Groq failed: {e}")

    if MISTRAL_AVAILABLE:
        try:
            print(f"  [{task}] Trying Mistral ({MISTRAL_MODEL})...")
            result = _call_mistral(prompt)
            _record_llm_attempt("Mistral", ok=True)
            return result
        except Exception as e:
            _record_llm_attempt("Mistral", ok=False)
            errors.append(f"Mistral: {e}")
            print(f"  [{task}] Mistral failed: {e}")

    if GLM_AVAILABLE:
        try:
            print(f"  [{task}] Trying GLM ({GLM_MODEL})...")
            result = _call_glm(prompt)
            _record_llm_attempt("GLM", ok=True)
            return result
        except Exception as e:
            _record_llm_attempt("GLM", ok=False)
            errors.append(f"GLM: {e}")
            print(f"  [{task}] GLM failed: {e}")

    if OLLAMA_AVAILABLE:
        try:
            print(f"  [{task}] Trying Ollama ({OLLAMA_MODEL})...")
            result = _call_ollama(prompt)
            _record_llm_attempt("Ollama", ok=True)
            return result
        except Exception as e:
            _record_llm_attempt("Ollama", ok=False)
            errors.append(f"Ollama: {e}")
            print(f"  [{task}] Ollama failed: {e}")

    raise Exception(f"All LLM providers failed for {task}: {'; '.join(errors)}")


# === LLM CALL ACCOUNTING (§6, AUDIT 2026-10-18) =============================
# Count every provider ATTEMPT, not just successes — the audit's cost
# scenario was a Gemini 503 followed by a Groq fallback (2 attempts, 1 job),
# and only counting successes would hide exactly that. The scrape path's
# only LLM consumer today is Crawl4AI-JustRemote's markdown extraction;
# agents.scrapper resets this at run start and reads+records it after the
# Crawl4AI pass into the YieldTracker. A yield floor decision stays MANUAL:
# one provider outage must not auto-disable a board (the recorded numbers
# carry the evidence instead).
import copy as _copy
import threading as _threading

_LLM_STATS_LOCK = _threading.Lock()
_LLM_CALL_STATS = {"attempts": 0, "successes": 0, "providers": {}}


def _record_llm_attempt(provider: str, ok: bool) -> None:
    with _LLM_STATS_LOCK:
        _LLM_CALL_STATS["attempts"] += 1
        if ok:
            _LLM_CALL_STATS["successes"] += 1
        slot = _LLM_CALL_STATS["providers"].setdefault(provider, {"attempts": 0, "ok": 0})
        slot["attempts"] += 1
        if ok:
            slot["ok"] += 1


def get_llm_call_stats(reset: bool = False) -> dict:
    """Snapshot of LLM provider attempts made by this process so far.

    reset=True atomically clears the counters after copying, so a caller
    reading at the end of a scrape pass gets exactly that pass's numbers.
    """
    with _LLM_STATS_LOCK:
        snapshot = _copy.deepcopy(_LLM_CALL_STATS)
        if reset:
            _LLM_CALL_STATS["attempts"] = 0
            _LLM_CALL_STATS["successes"] = 0
            _LLM_CALL_STATS["providers"] = {}
        return snapshot


def reset_llm_call_stats() -> None:
    """Clear the LLM attempt counters (start of a scrape run)."""
    get_llm_call_stats(reset=True)


# =============================================================================
# CV LOADING
# =============================================================================

def _resolve_cv_path(cv_path_override=None):
    """Resolve which CV file to load: explicit pick first, then CV_PATH env."""
    if cv_path_override:
        resolved = Path(cv_path_override)
        if not resolved.is_absolute():
            resolved = PROJECT_ROOT / resolved
        if resolved.exists():
            return resolved
        print(f"Selected CV not found: {cv_path_override} — falling back to CV_PATH")
    cv_path = os.getenv("CV_PATH", "").strip()
    if not cv_path:
        return None
    resolved = Path(cv_path)
    if not resolved.is_absolute():
        resolved = PROJECT_ROOT / resolved
    return resolved if resolved.exists() else None


def _load_cv_profile(cv_path_override=None):
    """Load the CV profile from the parsed CV.

    Uses the per-job picked CV (curator's ``selected_cv_path``) when one is
    given and exists on disk; falls back to ``CV_PATH`` otherwise so
    single-CV setups keep working unchanged.
    """
    try:
        resolved = _resolve_cv_path(cv_path_override)
        if resolved is None:
            return None
        from tools.cv_parser import parse_cv
        return parse_cv(str(resolved))
    except Exception:
        return None


# =============================================================================
# ROLE DETECTION
# =============================================================================

def _detect_role_category(job_title: str) -> tuple:
    """
    Detect role category from job title.
    Returns (category, role_hint, tone)
    """
    title_lower = job_title.lower()
    
    backend_keywords = ["backend", "back-end", "server-side", "api", "node", "python", 
                        "java", "go", "rust", "django", "flask", "spring", "express", 
                        "laravel", "rails", ".net", "c#"]
    frontend_keywords = ["frontend", "front-end", "ui", "react", "vue", "angular", 
                         "css", "html", "webpack", "next.js", "nuxt", "svelte"]
    fullstack_keywords = ["fullstack", "full-stack", "full stack", "mern", "mean", "jamstack"]
    mobile_keywords = ["mobile", "ios", "android", "react native", "flutter", "swift", "kotlin"]
    devops_keywords = ["devops", "sre", "site reliability", "platform", "infrastructure", "cloud"]
    
    if any(k in title_lower for k in backend_keywords):
        return "backend", "Focus on backend engineering: APIs, databases, system design, server optimization.", "backend engineer"
    elif any(k in title_lower for k in frontend_keywords):
        return "frontend", "Focus on frontend engineering: UI/UX, component architecture, state management, performance optimization.", "frontend developer"
    elif any(k in title_lower for k in fullstack_keywords):
        return "fullstack", "Balance frontend and backend skills. Show end-to-end ownership and architecture decisions.", "full stack developer"
    elif any(k in title_lower for k in mobile_keywords):
        return "mobile", "Focus on mobile development: cross-platform frameworks, native modules, app performance.", "mobile developer"
    elif any(k in title_lower for k in devops_keywords):
        return "devops", "Focus on infrastructure: CI/CD, cloud platforms, monitoring, automation.", "DevOps engineer"
    else:
        return "software", "Focus on general software engineering: problem solving, clean code, collaboration.", "software developer"


def _build_skill_section(cv_profile, job_tech_stack: str, role_category: str) -> str:
    """
    Build a personalized skills section that prioritizes job-relevant skills.
    """
    if not cv_profile:
        return ""
    
    all_skills = (
        cv_profile.get("skills", []) +
        cv_profile.get("frameworks", []) +
        cv_profile.get("databases", []) +
        cv_profile.get("languages", [])
    )
    
    if not all_skills:
        return ""
    
    # Match skills against job tech stack
    job_techs = [t.strip().lower() for t in job_tech_stack.split(",")] if job_tech_stack else []
    
    matched = []
    unmatched = []
    
    for skill in all_skills:
        skill_lower = skill.lower()
        is_match = any(jt in skill_lower or skill_lower in jt for jt in job_techs)
        if is_match:
            matched.append(skill)
        else:
            unmatched.append(skill)
    
    # Prioritize matched skills, then add others
    prioritized = matched[:6] + unmatched[:4]
    
    if not prioritized:
        return ""
    
    return f"Relevant skills: {', '.join(prioritized)}."


# =============================================================================
# COVER LETTER GENERATION
# =============================================================================

def generate_cover_letter(job_title, company, job_description, applicant_name="Mubashir",
                          tech_stack="", cv_profile=None, selected_cv_path=None):
    """
    Generate a tailored cover letter with role-specific tone and skill matching.
    Uses LLM fallback chain for reliability.

    Pass the curator's ``selected_cv_path`` (or a pre-loaded ``cv_profile``
    for that CV) so the letter is tailored to the picked profile when
    multi-CV matching chose one. Falls back to ``CV_PATH`` otherwise.
    """
    # Default for the except-path fallback letter (must exist even if
    # _detect_role_category itself throws on a bad job_title).
    role_category = "software"
    try:
        print(f"🤖 Generating cover letter for: {job_title} at {company}")

        # Load CV if not provided (picked CV first, primary CV fallback)
        if cv_profile is None:
            cv_profile = _load_cv_profile(selected_cv_path)

        # Detect role for proper tone
        role_category, role_hint, role_noun = _detect_role_category(job_title)
        
        # Build personalized skills section
        skills_section = _build_skill_section(cv_profile, tech_stack, role_category)
        
        # Build experience highlight with factual experience data
        experience_section = ""
        actual_years = 0
        if cv_profile and cv_profile.get("experience"):
            # Find most relevant experience
            experiences = cv_profile.get("experience", [])
            if experiences:
                top_exp = experiences[0]
                exp_title = top_exp.get("title", "Developer")
                exp_company = top_exp.get("company", "Previous Company")
                experience_section = f"Most recently, I worked as {exp_title} at {exp_company}."
            # Calculate actual years from CV for factual accuracy
            from tools.cv_parser import parse_cv
            import re
            # Calculate from experience durations
            intervals = []
            for exp in cv_profile.get("experience", []):
                duration = exp.get("duration", "")
                match = re.search(r'([A-Za-z]+)\.\s*(\d{4})\s*[–-]\s*([A-Za-z]+)\.\s*(\d{4})', duration)
                if match:
                    start_month, start_year, end_month, end_year = match.groups()
                    month_idx = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"].index(start_month[:3])
                    start = int(start_year) + (month_idx / 12)
                    month_idx = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"].index(end_month[:3])
                    end = int(end_year) + (month_idx / 12)
                    intervals.append((start, end))
            # Merge overlapping
            intervals.sort()
            merged = []
            for start, end in intervals:
                if merged and start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((start, end))
            actual_years = sum(end - start for start, end in merged)
        else:
            actual_years = cv_profile.get("years_experience", 0) if cv_profile else 0

        prompt = f"""Write a concise, enthusiastic cover letter (150-200 words) for a {role_noun} position.

TONE GUIDANCE: {role_hint}

JOB TITLE: {job_title}
COMPANY: {company}
JOB DESCRIPTION: {job_description[:500]}
{skills_section}
{experience_section}

FACTUAL CONSTRAINT: Your actual total professional experience is {actual_years:.1f} years. Do NOT claim more experience than this. Do NOT invent years of experience.

REQUIREMENTS:
- Open with specific interest in THIS company and THIS role
- Mention 2-3 relevant technologies from the job description that I have experience with
- Show enthusiasm and cultural fit
- Keep it under 200 words
- Sign as {applicant_name}
- Do NOT use generic phrases like "I am writing to express my interest"
- Do NOT mention technologies not relevant to this specific role
- Do NOT claim more years of experience than {actual_years:.1f}

Return ONLY the cover letter text, no explanations.""" 

        cover_letter = generate_with_fallback(prompt, task="cover_letter")
        
        # Validate
        if len(cover_letter) < 50:
            raise Exception("Cover letter too short")
        if applicant_name not in cover_letter:
            raise Exception("Cover letter missing applicant name")
            
        print("✅ Cover letter generated successfully!")
        return cover_letter
        
    except Exception as e:
        print(f"❌ Cover letter generation failed: {e}")
        return _generate_fallback_cover_letter(job_title, company, job_description, 
                                               applicant_name, role_category)


def _generate_fallback_cover_letter(job_title, company, job_description, applicant_name, role_category):
    """Generate a role-appropriate fallback cover letter."""
    
    role_phrases = {
        "backend": "backend systems and APIs",
        "frontend": "user interfaces and frontend architecture", 
        "fullstack": "end-to-end web applications",
        "mobile": "mobile applications",
        "devops": "cloud infrastructure and CI/CD pipelines",
        "software": "software solutions"
    }
    
    focus = role_phrases.get(role_category, "software development")
    
    return f"""Dear Hiring Manager,

I'm excited about the {job_title} opportunity at {company}. With hands-on experience building {focus}, I'm confident I can contribute from day one.

{job_description[:150]}...

I'd love to discuss how my background aligns with your team's needs. Thank you for your time and consideration.

Best regards,
{applicant_name}"""


# =============================================================================
# CREWAI INTEGRATION
# =============================================================================

def generate_cover_letter_from_job_data(job_data_json):
    """
    Generate cover letter from job data JSON (for CrewAI tools).
    """
    try:
        print("📝 Parsing job data for cover letter generation...")
        
        if isinstance(job_data_json, str):
            if not job_data_json.strip():
                print("❌ No job data found (empty string)")
                return None
            job_data = json.loads(job_data_json)
        else:
            job_data = job_data_json

        if not job_data:
            print("❌ No job data found")
            return None    
            
        if isinstance(job_data, list) and len(job_data) > 0:
            job = job_data[0]
        else:
            job = job_data
        
        job_title = job.get('job_title', 'Software Developer')
        company = job.get('company', 'the company')
        job_description = job.get('summary', job.get('description', 'Exciting development opportunity'))
        tech_stack = job.get('tech_stack', '')
        selected_cv_path = job.get('selected_cv_path', '') if isinstance(job, dict) else ''
        
        print(f"📋 Extracted: {job_title} at {company}")
        
        cv_profile = _load_cv_profile(selected_cv_path or None)
        cover_letter = generate_cover_letter(job_title, company, job_description, 
                                             "Mubashir", tech_stack, cv_profile,
                                             selected_cv_path=selected_cv_path or None)
        
        # Save PDF
        try:
            pdf_path = save_cover_letter_pdf(cover_letter, job_title, company=company, cv_profile=cv_profile)
            print(f"📄 PDF saved: {pdf_path}")
        except Exception as pdf_error:
            print(f"⚠️ PDF save failed: {pdf_error}")
        
        return cover_letter
        
    except Exception as e:
        error_msg = f"Cover letter generation failed: {e}"
        print(f"❌ {error_msg}")
        return f"Error: {error_msg}"


# =============================================================================
# MARKDOWN JOB EXTRACTION
# =============================================================================

JOB_EXTRACT_FIELDS = (
    "job_title", "company", "salary", "tech_stack", "timezone",
    "apply_url", "summary", "posted_date_iso",
)


def _coerce_text(value) -> str:
    """Flatten any LLM-returned value (str, list, dict, scalar) to text.

    Models occasionally ignore the requested field types and emit
    ``"tech_stack": ["Python", "AWS"]``-style arrays. Downstream pipeline
    stages call ``.strip()``/``.split()`` on these fields, so they must
    always arrive as strings.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return ", ".join(part for part in (_coerce_text(v) for v in value) if part)
    if isinstance(value, dict):
        return _coerce_text(list(value.values()))
    return str(value).strip()


def _normalize_extracted_job(job) -> dict:
    """Coerce one extracted job to the documented string-field schema."""
    if not isinstance(job, dict):
        return {}
    return {field: _coerce_text(job.get(field)) for field in JOB_EXTRACT_FIELDS}


def extract_jobs_from_markdown(markdown: str) -> list:
    """
    Extract developer jobs from crawler markdown using LLM with fallback.
    """
    if not markdown:
        return []

    prompt = f"""
Extract all job listings from the following content.
Return a JSON array with these fields:
job_title, company, salary, tech_stack, timezone, apply_url, summary, posted_date_iso.

Only include software/developer jobs. Skip senior, lead, principal, staff, manager,
director, and head-of-engineering roles.

Content:
{markdown[:8000]}

Return ONLY valid JSON, no markdown fences and no explanation.
"""

    try:
        text = generate_with_fallback(prompt, task="markdown_extraction")
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            parsed = parsed.get("jobs", [])
        if not isinstance(parsed, list):
            return []
        return [_normalize_extracted_job(job) for job in parsed]
    except Exception as e:
        print(f"❌ Markdown extraction failed: {e}")
        return []


# =============================================================================
# PDF SAVING — Unicode-safe
# =============================================================================

def sanitize_filename(s):
    return re.sub(r'[\\/*?:"<>|]', "", s)


def save_cover_letter_pdf(text, job_title, company="Company", folder="cover_letters", cv_profile=None, cv_path=None):
    """Save cover letter as an ATS-optimized, beautifully styled single-page PDF.

    ``cv_profile``/``cv_path`` carry the curator's picked CV so the header
    contact block matches the profile the letter was tailored from. When
    omitted, the primary ``CV_PATH`` profile is used (backward compatible).
    """
    try:
        os.makedirs(folder, exist_ok=True)
        now_str = datetime.now().strftime("%B %d, %Y")
        now_file = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        filename = f"{sanitize_filename(job_title)}_{now_file}.pdf"
        filepath = os.path.join(folder, filename)

        if cv_profile is None:
            cv_profile = _load_cv_profile(cv_path)
        candidate_name = cv_profile.get("name", "Applicant") if cv_profile else "Applicant"
        email = cv_profile.get("email", "") if cv_profile else ""
        phone = cv_profile.get("phone", "") if cv_profile else ""
        location = cv_profile.get("location", "") if cv_profile else ""
        linkedin = cv_profile.get("linkedin", "") if cv_profile else ""
        github = cv_profile.get("github", "") if cv_profile else ""

        contact_parts = [p for p in [email, phone, location, linkedin, github] if p]

        passes = [
            {"margin": 14, "font_size": 10.5, "line_height": 5.2, "gap": 4},
            {"margin": 12, "font_size": 9.5,  "line_height": 4.6, "gap": 3},
            {"margin": 10, "font_size": 9.0,  "line_height": 4.2, "gap": 2},
        ]

        for pass_cfg in passes:
            pdf = UnicodePDF(margin=pass_cfg["margin"])
            font_size = pass_cfg["font_size"]
            lh = pass_cfg["line_height"]
            gap = pass_cfg["gap"]

            # Header matching resume
            pdf.add_header(candidate_name, title=f"Application: {job_title}", contact_info=contact_parts)

            # Date & Subject Line
            pdf.set_normal(9)
            pdf.use_text_color(pdf.COLOR_MUTED)
            pdf.cell(0, 5, f"Date: {now_str}", align='L', new_line=True)
            if company and company != "Company" and company != "the company":
                pdf.cell(0, 5, f"To: Hiring Manager at {company}", align='L', new_line=True)
            
            pdf.ln(2)
            pdf.set_bold(10)
            pdf.use_text_color(pdf.COLOR_SECONDARY)
            pdf.cell(0, 5, f"RE: {job_title} Position", align='L', new_line=True)
            pdf.ln(gap)

            # Body Paragraphs
            paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
            for p in paragraphs:
                if p.startswith("#") or p.startswith("RE:") or p.startswith("Subject:"):
                    continue
                
                # Check for signature closing
                if p.lower().startswith("best regards") or p.lower().startswith("sincerely") or p.lower().startswith("thank you"):
                    pdf.ln(gap)
                    pdf.set_bold(10)
                    pdf.use_text_color(pdf.COLOR_PRIMARY)
                    pdf.multi_cell(pdf.get_printable_width(), lh, p)
                else:
                    pdf.set_normal(font_size)
                    pdf.use_text_color(pdf.COLOR_TEXT)
                    pdf.multi_cell(pdf.get_printable_width(), lh, p)
                    pdf.ln(gap)

            if pdf.page_count <= 1:
                pdf.output(filepath)
                print(f"[OK] ATS 1-page Cover Letter saved to: {filepath}")
                return filepath

        pdf.output(filepath)
        print(f"[OK] ATS Cover Letter saved to: {filepath} (Pass 3 compact)")
        return filepath

    except Exception as e:
        print(f"[ERROR] PDF save error: {e}")
        return None


# =============================================================================
# TEST
# =============================================================================

def test_cover_letter_generation():
    """Test cover letter with different role types."""
    test_cases = [
        {
            "job_title": "Backend Engineer",
            "company": "Stripe",
            "description": "Build high-performance APIs and payment systems using Python and Go.",
            "tech_stack": "Python, Go, PostgreSQL, Redis, Kubernetes"
        },
        {
            "job_title": "Frontend Developer",
            "company": "Vercel",
            "description": "Build the Next.js platform and developer tools with React and TypeScript.",
            "tech_stack": "React, TypeScript, Next.js, CSS, Vercel"
        },
        {
            "job_title": "Full Stack Developer",
            "company": "StartupXYZ",
            "description": "Own end-to-end features from database to UI.",
            "tech_stack": "Node.js, React, MongoDB, AWS"
        }
    ]
    
    for test in test_cases:
        print(f"\n{'='*50}")
        print(f"Testing: {test['job_title']} at {test['company']}")
        print(f"{'='*50}")
        
        letter = generate_cover_letter(
            test["job_title"],
            test["company"],
            test["description"],
            "Mubashir",
            test["tech_stack"]
        )
        print(f"\nGenerated letter ({len(letter)} chars):")
        print(letter[:300] + "...")


if __name__ == "__main__":
    test_cover_letter_generation()