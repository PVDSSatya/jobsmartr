import os
import re
import json
import logging
import httpx
from typing import Optional, Dict, Any, List

logger = logging.getLogger("emergentintegrations")

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
FALLBACK_GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-flash-latest",
]
RETIRED_GEMINI_MODELS = {
    "gemini-1.5-flash",
    "gemini-1.5-flash-latest",
    "gemini-1.5-flash-001",
    "gemini-1.5-flash-002",
    "gemini-1.5-pro",
    "gemini-1.5-pro-latest",
    "gemini-1.0-pro",
    "gemini-pro",
}
_DISCOVERED_MODELS_CACHE: Dict[str, List[str]] = {}


def _resolve_api_key(explicit_key: Optional[str] = None) -> str:
    candidates = [
        explicit_key,
        os.environ.get("GEMINI_API_KEY"),
        os.environ.get("GOOGLE_API_KEY"),
        os.environ.get("GOOGLE_AI_API_KEY"),
        os.environ.get("AI_API_KEY"),
        os.environ.get("LLM_API_KEY"),
        os.environ.get("REACT_APP_GEMINI_API_KEY"),
        os.environ.get("EMERGENT_LLM_KEY"),
    ]
    for k in candidates:
        if k and k.strip():
            return k.strip()
    return ""


def _is_real_key(key: str) -> bool:
    return bool(key) and key.lower() not in {"mock", "placeholder", "your_key_here", "your_gemini_api_key_here", "sk-mock"}


class UserMessage:
    def __init__(self, text: str):
        self.text = text


class LlmChat:
    def __init__(self, api_key: Optional[str] = None, session_id: Optional[str] = None, system_message: Optional[str] = None):
        self.api_key = _resolve_api_key(api_key)
        self.session_id = session_id or ""
        self.system_message = system_message or ""
        self.provider = "gemini"
        env_model = (
            os.environ.get("GEMINI_MODEL")
            or os.environ.get("AI_MODEL")
            or os.environ.get("LLM_MODEL")
            or ""
        ).strip()
        if env_model and env_model.lower() not in RETIRED_GEMINI_MODELS:
            self.model = env_model
        else:
            self.model = DEFAULT_GEMINI_MODEL

    def with_model(self, provider: str, model: str):
        env_model = (
            os.environ.get("GEMINI_MODEL")
            or os.environ.get("AI_MODEL")
            or os.environ.get("LLM_MODEL")
            or ""
        ).strip()
        if env_model and env_model.lower() not in RETIRED_GEMINI_MODELS:
            self.model = env_model
        elif model and ("gemini" in model.lower()) and model.lower() not in RETIRED_GEMINI_MODELS:
            self.model = model
        else:
            self.model = DEFAULT_GEMINI_MODEL
        self.provider = "gemini"
        return self

    async def _discover_models(self, client: httpx.AsyncClient) -> List[str]:
        """Query Google AI Studio /v1beta/models to find active Flash/Pro models for this key."""
        cached = _DISCOVERED_MODELS_CACHE.get(self.api_key)
        if cached is not None:
            return cached

        discovered: List[str] = []
        try:
            r = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": self.api_key},
                params={"key": self.api_key},
            )
            if r.status_code == 200:
                models = r.json().get("models", [])
                flash_models = []
                other_gemini = []
                for m in models:
                    methods = m.get("supportedGenerationMethods", [])
                    name = (m.get("name") or "").replace("models/", "")
                    if "generateContent" not in methods or not name.startswith("gemini-"):
                        continue
                    if any(skip in name for skip in ("embedding", "imagen", "veo", "aqa", "tts", "robotics")):
                        continue
                    if "flash" in name:
                        flash_models.append(name)
                    else:
                        other_gemini.append(name)
                # Prefer newest/stable flash variants first
                flash_models.sort(reverse=True)
                discovered = flash_models + other_gemini
                if discovered:
                    _DISCOVERED_MODELS_CACHE[self.api_key] = discovered
        except Exception as e:
            logger.warning(f"Gemini model discovery failed: {e}")
        return discovered

    async def _call_model(self, client: httpx.AsyncClient, model_name: str, prompt: str) -> httpx.Response:
        clean_name = model_name.replace("models/", "").strip()
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_name}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        payload: Dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}],
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 8192,
                "responseMimeType": "application/json",
            },
        }
        if self.system_message:
            payload["systemInstruction"] = {
                "parts": [{"text": self.system_message}]
            }

        resp = await client.post(endpoint, headers=headers, params={"key": self.api_key}, json=payload)

        # Retry without responseMimeType/systemInstruction if the model rejects structured config (400)
        if resp.status_code == 400 and "API_KEY_INVALID" not in resp.text and "API key not valid" not in resp.text:
            retry_prompt = f"{self.system_message}\n\n{prompt}" if self.system_message else prompt
            retry_payload = {
                "contents": [{"role": "user", "parts": [{"text": retry_prompt}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 8192},
            }
            resp = await client.post(endpoint, headers=headers, params={"key": self.api_key}, json=retry_payload)

        return resp

    @staticmethod
    def _extract_text(data: Dict[str, Any]) -> str:
        candidates = data.get("candidates", [])
        if not candidates or not isinstance(candidates, list):
            return ""
        parts = candidates[0].get("content", {}).get("parts", [])
        if not parts or not isinstance(parts, list):
            return ""
        # Skip internal thinking parts emitted by Gemini 2.5 / 3 reasoning models
        answer_parts = [
            p.get("text", "")
            for p in parts
            if isinstance(p, dict) and "text" in p and not p.get("thought")
        ]
        if answer_parts:
            return "".join(answer_parts)
        return "".join(p.get("text", "") for p in parts if isinstance(p, dict) and "text" in p)

    async def send_message(self, message: UserMessage) -> str:
        prompt = message.text

        # Only use deterministic mock fallback when running without a real API key
        if not _is_real_key(self.api_key):
            return self._generate_fallback(prompt)

        # Build deduplicated ordered candidate list
        candidates: List[str] = []
        for m in [self.model, *FALLBACK_GEMINI_MODELS]:
            if m and m not in candidates and m.lower() not in RETIRED_GEMINI_MODELS:
                candidates.append(m)

        last_error = "No response from Gemini API"
        try:
            async with httpx.AsyncClient(timeout=90.0) as client:
                tried = set()
                idx = 0
                discovered_added = False

                while idx < len(candidates):
                    model_name = candidates[idx]
                    idx += 1
                    if model_name in tried:
                        continue
                    tried.add(model_name)

                    resp = await self._call_model(client, model_name, prompt)
                    if resp.status_code == 200:
                        text = self._extract_text(resp.json())
                        if text:
                            return text
                        last_error = f"Empty candidate text from {model_name}: {resp.text[:300]}"
                        logger.warning(last_error)
                        continue

                    last_error = f"Gemini model '{model_name}' HTTP {resp.status_code}: {resp.text[:300]}"
                    logger.warning(last_error)

                    # Fail fast on invalid API key (400/401/403 API key error)
                    if resp.status_code in (401, 403) or "API_KEY_INVALID" in resp.text or "API key not valid" in resp.text:
                        raise RuntimeError("Invalid Gemini API key. Check GEMINI_API_KEY in your environment variables.")

                    # On 404 (model retired/not found) or 429 (quota on current model), discover active models dynamically
                    if resp.status_code in (404, 429) and not discovered_added:
                        discovered_added = True
                        for dm in await self._discover_models(client):
                            if dm not in tried and dm not in candidates:
                                candidates.append(dm)

        except RuntimeError:
            raise
        except Exception as e:
            last_error = f"Gemini API request failed: {e}"
            logger.error(last_error)

        raise RuntimeError(last_error)

    def _generate_fallback(self, prompt: str) -> str:
        prompt_lower = prompt.lower()
        if "analyze the following resume and produce a json object" in prompt_lower or "exact schema" in prompt_lower:
            return json.dumps({
                "parsed": {
                    "name": "Candidate",
                    "email": "candidate@example.com",
                    "phone": "+91 9876543210",
                    "skills": ["Python", "FastAPI", "React", "Docker", "PostgreSQL", "MongoDB", "REST APIs", "Git"],
                    "experience": [
                        {
                            "role": "Senior Software Engineer",
                            "company": "Tech Corp",
                            "duration": "2022 - Present",
                            "bullets": [
                                "Engineered scalable REST microservices serving over 1M daily requests.",
                                "Reduced API latency by 35% through database optimization and caching.",
                                "Mentored junior engineers and instituted code review standards."
                            ]
                        }
                    ],
                    "education": [
                        {
                            "degree": "B.Tech in Computer Science",
                            "institution": "Institute of Technology",
                            "year": "2020"
                        }
                    ],
                    "projects": [
                        {
                            "name": "Career Intelligence Platform",
                            "description": "Full-stack analytics app with automated resume parsing and job matching."
                        }
                    ]
                },
                "ats": {
                    "total": 82,
                    "breakdown": {
                        "keyword_match": 29,
                        "skills_match": 17,
                        "experience_relevance": 16,
                        "formatting": 12,
                        "education": 8
                    }
                },
                "heatmap": [
                    {"section": "Summary", "status": "green", "comment": "Concise and impact-driven professional summary."},
                    {"section": "Experience", "status": "green", "comment": "Strong measurable achievements with percentages."},
                    {"section": "Skills", "status": "yellow", "comment": "Good foundation; could highlight cloud orchestration & CI/CD."},
                    {"section": "Education", "status": "green", "comment": "Well structured with clear graduation details."},
                    {"section": "Projects", "status": "green", "comment": "Directly demonstrates applied full-stack capabilities."},
                    {"section": "Formatting", "status": "green", "comment": "Clean single-column ATS readable structure."}
                ],
                "weaknesses": [
                    "Could include more specific metrics regarding cost savings or user acquisition.",
                    "Missing explicitly listed cloud certifications or DevOps pipeline tools."
                ],
                "suggestions": [
                    "Add Kubernetes and CI/CD tools to the core technical competencies.",
                    "Highlight quantifiable business impact for top projects.",
                    "Include links to live project demos or GitHub repositories."
                ],
                "recommended_jobs": [
                    {"role": "Senior Backend Engineer", "match": 88, "salary_min_lpa": 18, "salary_max_lpa": 32, "why": "Strong backend microservices and database proficiency."},
                    {"role": "Full Stack Developer", "match": 84, "salary_min_lpa": 15, "salary_max_lpa": 28, "why": "Demonstrated hands-on experience in both frontend and backend ecosystems."},
                    {"role": "Cloud Software Engineer", "match": 78, "salary_min_lpa": 16, "salary_max_lpa": 30, "why": "Solid foundations in containerization and modern API architectures."},
                    {"role": "Technical Lead", "match": 74, "salary_min_lpa": 26, "salary_max_lpa": 45, "why": "Demonstrated track record of mentoring and architecture design."}
                ],
                "skill_gaps": [
                    {"skill": "Kubernetes & Helm", "reason": "Crucial for high-availability enterprise cloud platforms.", "unlocks_role": "Cloud Platform Architect"},
                    {"skill": "System Observability (Prometheus/Grafana)", "reason": "Essential for large scale production reliability.", "unlocks_role": "Site Reliability Engineer"}
                ],
                "missing_keywords": ["Kubernetes", "CI/CD", "Redis", "Terraform", "Microservices"]
            })

        elif "compare this resume against the job description" in prompt_lower or "ats jd-matching engine" in prompt_lower:
            return json.dumps({
                "match_score": 85,
                "matched_keywords": ["Python", "FastAPI", "REST APIs", "Docker", "PostgreSQL", "Git"],
                "missing_keywords": ["Kubernetes", "Redis", "Kafka"],
                "strengths": [
                    "High alignment with core backend stack and API architecture requirements.",
                    "Documented experience with microservices and database query optimization."
                ],
                "gaps": [
                    "Job description highlights message streaming (Kafka) which is not explicitly listed in resume.",
                    "Distributed caching tools (e.g. Redis) could be explicitly highlighted."
                ],
                "verdict": "Strong candidate alignment with 85% keyword and experience match. Highly recommended for interview."
            })

        elif "rewrite the weakest parts of this resume" in prompt_lower or "senior resume coach" in prompt_lower:
            return json.dumps({
                "optimized_summary": "Results-oriented Senior Software Engineer with 5+ years of experience designing high-throughput microservices, scalable distributed APIs, and performant data layers. Track record of reducing API latency by 35% and accelerating deployment cycles.",
                "rewritten_bullets": [
                    {
                        "original": "Worked on backend APIs and microservices",
                        "improved": "Architected and deployed 12+ high-availability RESTful microservices using FastAPI, scaling throughput to 1.5M daily requests with 99.98% uptime",
                        "why": "Added quantifiable throughput numbers, uptime metrics, and specific framework details."
                    },
                    {
                        "original": "Helped team with deployments and code reviews",
                        "improved": "Spearheaded automated CI/CD deployment pipelines using Docker, reducing release cycle time by 60% and mentoring 4 junior engineers",
                        "why": "Highlighted leadership, containerization technologies, and measurable velocity improvements."
                    },
                    {
                        "original": "Managed database queries and performance",
                        "improved": "Optimized MongoDB and PostgreSQL schema indexing, slashing p95 database query latency by 45% under peak traffic",
                        "why": "Demonstrates deep database optimization skills and measurable latency improvements."
                    }
                ],
                "added_keywords": ["Microservices", "FastAPI", "Docker", "CI/CD", "High Availability", "Query Optimization"],
                "action_verbs_used": ["Architected", "Spearheaded", "Engineered", "Optimized", "Streamlined"],
                "projected_ats_gain": 15
            })

        return json.dumps({"status": "ok", "message": "Processed successfully"})
