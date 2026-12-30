"""Error answers of the providers, each with the place where its form was found on 2026-12-30.

Ids and numbers are shortened or replaced. Neither provider documents the whole body of a 429.
"""

from typing import Any

GEMINI_QUOTA = "type.googleapis.com/google.rpc.QuotaFailure"
GEMINI_RETRY = "type.googleapis.com/google.rpc.RetryInfo"


def gemini_429(*quota_ids: str, retry_delay: str | None = None) -> list[dict[str, Any]]:
    """The OpenAI-compatible endpoint wraps the error in a list.

    discuss.ai.google.dev/t/82899 (list, QuotaFailure, Help, RetryInfo)
    """
    details: list[dict[str, Any]] = [
        {
            "@type": GEMINI_QUOTA,
            "violations": [
                {"quotaId": name, "quotaDimensions": {"location": "global"}} for name in quota_ids
            ],
        },
        {"@type": "type.googleapis.com/google.rpc.Help", "links": [{"url": "https://ai.google.dev"}]},
    ]
    if retry_delay is not None:
        details.append({"@type": GEMINI_RETRY, "retryDelay": retry_delay})
    message = "You exceeded your current quota, please check your plan and billing details."
    return [{"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED", "details": details}}]


# discuss.ai.google.dev/t/96899: a day limit that suggests to come back after one second.
GEMINI_DAY = gemini_429("GenerateRequestsPerDayPerProjectPerModel-FreeTier", retry_delay="1s")
# discuss.ai.google.dev/t/82899
GEMINI_MINUTE = gemini_429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", retry_delay="58s")
GEMINI_DAY_AND_MINUTE = gemini_429(
    "GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
    "GenerateContentInputTokensPerModelPerDay-FreeTier",
    retry_delay="58s",
)
# discuss.ai.google.dev/t/177317: no details and no Retry-After.
GEMINI_BARE = [
    {"error": {"code": 429, "message": "Resource has been exhausted", "status": "RESOURCE_EXHAUSTED"}}
]
# Our own provider check of 2026-12-20.
GEMINI_OVERLOADED = [
    {"error": {"code": 503, "message": "This model is experiencing high demand.", "status": "UNAVAILABLE"}}
]


def groq_error(message: str, *, kind: str = "tokens", code: str = "rate_limit_exceeded") -> dict[str, Any]:
    return {"error": {"message": message, "type": kind, "code": code}}


# meta.discourse.org/t/402334: 429 for the day, and 413 for a request above the minute limit.
GROQ_DAY_TOKENS = groq_error(
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` on tokens per day (TPD): "
    "Limit 200000, Used 193487, Requested 7464. Please try again in 6m50s."
)
GROQ_TOO_LARGE = groq_error(
    "Request too large for model `openai/gpt-oss-120b` in organization `org_x` on tokens per minute (TPM): "
    "Limit 8000, Requested 8102, please reduce your message size and try again."
)
# support.vapi.ai/t/26926331, as quoted by a search engine.
GROQ_DAY_REQUESTS = groq_error(
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` on requests per day (RPD): "
    "Limit 1000, Used 1000, Requested 1. Please try again in 1m8.977s.",
    kind="requests",
)
# The same text with the minute limits that console.groq.com/docs/rate-limits lists.
GROQ_MINUTE = groq_error(
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` on tokens per minute (TPM): "
    "Limit 8000, Used 7000, Requested 2000. Please try again in 7.5s."
)
# community.groq.com/t/941 and /1306: also in strict mode.
GROQ_BAD_GENERATION = groq_error(
    "Generated JSON does not match the expected schema.",
    kind="invalid_request_error",
    code="json_validate_failed",
)
