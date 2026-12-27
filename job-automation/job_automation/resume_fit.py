"""Compare a job's technical skills against the exact résumé PDF sent to employers."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import re
from typing import Any
import unicodedata

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from job_automation.kb_bridge import CandidateKB


MIN_RESUME_FIT = 80
ORIGINAL_RESUME_FILENAME = "resume.pdf"

# Synonyms count as one skill. Include common skills outside the candidate's stack.
SKILL_NAMES = (
    "Python", "FastAPI", "Django", "Flask", "Pydantic", "Java", "Spring Boot", "Kotlin",
    "TypeScript", "JavaScript", "Express", "NestJS", "React", "Angular", "Vue", "Svelte",
    "HTML", "CSS", "Ruby", "Ruby on Rails", "PHP", "Laravel", "C#", ".NET", "C++", "Rust",
    "Scala", "Elixir", "Haskell", "Swift", "Perl", "SQL", "Oracle", "MySQL", "Redis",
    "Celery", "MongoDB", "DynamoDB", "Cassandra", "SQLite", "Supabase", "Elasticsearch",
    "OpenSearch", "BigQuery", "Snowflake", "Databricks", "Spark", "Kafka", "RabbitMQ",
    "Airflow", "dbt", "Flink", "Docker", "Kubernetes", "Terraform", "Ansible", "Azure",
    "Linux", "S3", "CloudWatch", "Prometheus", "Grafana", "Jenkins", "GitHub Actions",
    "OpenTelemetry", "OAuth2", "OIDC", "GraphQL", "gRPC", "OpenAPI", "WebSockets", "pytest",
    "LangGraph", "LangChain", "LiteLLM", "Claude", "Gemini", "OpenAI", "Hugging Face",
    "PyTorch", "TensorFlow", "JAX", "CUDA", "vLLM", "TensorRT", "ONNX", "MLflow", "Kubeflow",
    "MLOps", "pandas", "NumPy", "XGBoost", "LightGBM", "embeddings", "FAISS", "Pinecone",
    "ChromaDB", "pgvector", "LangSmith", "Langfuse", "DeepEval", "prompt engineering",
    "tool calling", "structured outputs", "fine-tuning", "microservices", "distributed systems",
)
SKILL_ALIASES = {
    "Node.js": ("node.js", "nodejs"),
    "Next.js": ("next.js", "nextjs"),
    "Go": ("golang", "go programming"),
    "PostgreSQL": ("postgresql", "postgres"),
    "REST APIs": ("rest api", "rest apis", "restful api", "restful apis"),
    "AWS": ("aws", "amazon web services"),
    "GCP": ("gcp", "google cloud", "google cloud platform"),
    "ECS": ("ecs", "elastic container service"),
    "CI/CD": ("ci/cd", "ci cd", "continuous integration", "continuous delivery"),
    "Amazon Bedrock": ("amazon bedrock", "bedrock"),
    "LLMs": ("llm", "llms", "large language model", "large language models"),
    "RAG": ("rag", "retrieval augmented generation"),
    "MCP": ("mcp", "model context protocol"),
    "OCR": ("ocr", "optical character recognition"),
    "VLMs": ("vlm", "vlms", "vision language model", "vision language models"),
    "scikit-learn": ("scikit learn", "sklearn"),
    "vector databases": ("vector database", "vector databases", "vector db", "vector dbs"),
}
SKILL_PATTERNS = {
    name: re.compile(r"(?<![\w+#])(?:" + "|".join(re.escape(alias.replace("-", " ")) for alias in aliases) + r")(?![\w+#])")
    for name, aliases in {**{name: (name.lower(),) for name in SKILL_NAMES}, **SKILL_ALIASES}.items()
}
REQUIRED_HEADING = re.compile(
    r"(?:minimum |required |basic |technical |job |key |essential |core )?"
    r"(?:qualifications|requirements|skills)(?: and experience)?|"
    r"what (?:you(?:'ll| will) (?:need|bring)|we(?:'re| are) looking for)|"
    r"about you|your profile|must haves?", re.IGNORECASE,
)
OTHER_HEADING = re.compile(
    r"(?:preferred|desired|bonus|additional) (?:qualifications|skills|requirements)|"
    r"nice to haves?|bonus points|preferred|benefits|perks|compensation|salary|"
    r"(?:key |job )?responsibilities|what you(?:'ll| will) do|(?:about )?(?:us|the company)|"
    r"our (?:stack|benefits|offer)|what we offer|why join(?: us)?|how to apply", re.IGNORECASE,
)


def _skills(text: str) -> frozenset[str]:
    normalized = unicodedata.normalize("NFKC", text).lower()
    normalized = re.sub(r"[-‐‑–]", " ", normalized)
    normalized = " ".join(normalized.split())
    return frozenset(name for name, pattern in SKILL_PATTERNS.items() if pattern.search(normalized))


def _required_text(description: str) -> str:
    sections: list[str] = []
    found_requirements = False
    in_requirements = False
    for line in description.splitlines():
        heading, _, content = line.partition(":")
        heading = heading.strip(" #*\t").replace("-", " ").replace("’", "'")
        if REQUIRED_HEADING.fullmatch(heading):
            found_requirements = in_requirements = True
            sections.append(content)
        elif OTHER_HEADING.fullmatch(heading):
            in_requirements = False
        elif in_requirements:
            sections.append(line)
    return "\n".join(sections) if found_requirements else description


@dataclass(frozen=True)
class OriginalResume:
    pdf: bytes
    skills: frozenset[str]

    def match(self, description: str, *, threshold: float = MIN_RESUME_FIT) -> dict[str, Any]:
        if not 0 < threshold <= 100:
            raise ValueError("Résumé fit threshold must be greater than 0 and at most 100.")
        required = _skills(_required_text(description))
        matched = required & self.skills
        score = round(100 * len(matched) / len(required), 1) if len(required) >= 2 else None
        return {
            "score": score,
            "threshold": threshold,
            "passes": score is not None and len(matched) * 100 >= len(required) * threshold,
            "matched_skills": sorted(matched),
            "missing_skills": sorted(required - matched),
        }


def load_original_resume(kb: CandidateKB) -> OriginalResume:
    configured = os.environ.get("JOB_AUTOMATION_RESUME_PDF")
    path = Path(configured).expanduser() if configured else kb.kb_root / "inputs" / "resumes" / kb.resume_filename()
    try:
        pdf = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"Place your original résumé PDF at {path} or set JOB_AUTOMATION_RESUME_PDF.") from exc
    try:
        reader = PdfReader(BytesIO(pdf))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except (PyPdfError, ValueError, OSError) as exc:
        raise ValueError("The original résumé PDF could not be read. Use a readable, unlocked PDF.") from exc
    skills = _skills(text)
    if len(skills) < 2:
        raise ValueError("The original résumé PDF has too little readable skills text to score. Use a text-based PDF.")
    if kb.check_confidential(text):
        raise ValueError("The original résumé PDF contains terms restricted by your confidentiality settings.")
    return OriginalResume(pdf, skills)


def require_resume_fit(resume: OriginalResume, description: str, *, threshold: float = MIN_RESUME_FIT) -> dict[str, Any]:
    match = resume.match(description, threshold=threshold)
    if match["score"] is None:
        raise ValueError("The JD has too few recognizable technical skills to score against your résumé.")
    if not match["passes"]:
        missing = ", ".join(match["missing_skills"])
        raise ValueError(f"Résumé fit is {match['score']:g}%. Applications require at least {threshold:g}%. Missing from the résumé: {missing}.")
    return match
