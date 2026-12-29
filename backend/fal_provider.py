"""
Fal queue API client.

No requests are made unless its methods are explicitly called.
No default model or real API key is configured.
"""

import os
import json
import math
import re
from urllib.parse import urlparse

import requests

from provider_credentials import get_provider_credential
from provider_errors import (
    RenderProviderError,
    classify_http_status,
)
from video_provider import validate_prompt


MODEL_PATTERN = re.compile(
    r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*$"
)

QUEUE_HOST = "queue.fal.run"


def validate_model_id(model_id):
    if not isinstance(model_id, str):
        raise ValueError("Fal model ID must be a string")

    model_id = model_id.strip()

    if not MODEL_PATTERN.fullmatch(model_id):
        raise ValueError("Invalid Fal model ID")

    return model_id


def validate_queue_url(url):
    """
    Accept only HTTPS URLs hosted by queue.fal.run.

    Prevent callers from passing arbitrary internal URLs.
    """
    if not isinstance(url, str):
        raise ValueError("Invalid queue URL")

    parsed = urlparse(url)

    if (
        parsed.scheme != "https"
        or parsed.hostname != QUEUE_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/")
    ):
        raise ValueError("Untrusted Fal queue URL")

    return url


class FalQueueClient:
    def __init__(
        self,
        model_id=None,
        api_key=None,
        session=None,
        timeout=30,
        one_clip=False,
    ):
        selected = model_id or os.getenv("FAL_MODEL_ID", "")
        self.one_clip = one_clip is True
        self.model_id = selected if self.one_clip and selected == "wan/v2.6/text-to-video" else validate_model_id(selected)
        if self.one_clip and self.model_id != "wan/v2.6/text-to-video":
            raise ValueError("One-clip model mismatch")

        self.api_key = (
            api_key
            if api_key is not None
            else get_provider_credential("fal")
        )

        if not self.api_key:
            raise ValueError("Fal API key is required")

        self.session = session or requests.Session()
        if self.one_clip and isinstance(self.session, requests.Session):
            self.session.trust_env = False
            if any(a.max_retries.total != 0 for a in self.session.adapters.values()):
                raise ValueError("One-clip transport retries prohibited")
        if self.one_clip and (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30):
            raise ValueError("One-clip timeout rejected")
        self.timeout = timeout

        if timeout <= 0:
            raise ValueError("Timeout must be positive")

    def _headers(self):
        headers = {
            "Authorization": f"Key {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.one_clip:
            headers.update({"X-Fal-No-Retry": "1", "X-Fal-Store-IO": "0",
                            "x-app-fal-disable-fallback": "true"})
        return headers

    def _request(self, method, url, *, extra_headers=None, timeout=None, **kwargs):
        validate_queue_url(url)
        if timeout is None:
            timeout = self.timeout
        elif (type(timeout) not in (int, float) or not math.isfinite(timeout)
              or not 0 < timeout <= self.timeout):
            raise ValueError("Request timeout must be positive and within the client bound")
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)

        if self.one_clip:
            kwargs["stream"] = True
        try:
            response = self.session.request(
                method,
                url,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
                **kwargs,
            )
        except requests.Timeout as exc:
            raise classify_http_status(504) from exc
        except requests.RequestException as exc:
            raise RenderProviderError(
                "Fal network request failed",
                retryable=True,
                error_code="provider_network",
            ) from exc

        if response.status_code >= 400:
            if self.one_clip:
                response.close()
            raise classify_http_status(response.status_code)

        if not 200 <= response.status_code < 300:
            if self.one_clip:
                response.close()
            raise RenderProviderError(
                "Unexpected Fal response status",
                error_code="provider_http_error",
            )

        try:
            if self.one_clip:
                payload = bytearray()
                try:
                    for chunk in response.iter_content(chunk_size=16384):
                        if len(payload)+len(chunk)>1024*1024:
                            raise ValueError("Provider response oversized")
                        payload.extend(chunk)
                    result = json.loads(payload)
                finally:
                    response.close()
            else:
                result = response.json()
        except ValueError as exc:
            raise RenderProviderError(
                "Fal returned invalid JSON",
                error_code="provider_invalid_response",
            ) from exc

        if not isinstance(result, dict):
            raise RenderProviderError(
                "Fal response must be a JSON object",
                error_code="provider_invalid_response",
            )

        return result

    def submit(self, prompt, *, operation_id=None, duration_s=None):
        prompt = validate_prompt(prompt)

        url = f"https://{QUEUE_HOST}/{self.model_id}"

        extra = None
        if self.one_clip:
            # The job's own operation ID travels with the POST as a Fal request
            # tag, so an accepted request whose ID was never recorded can later
            # be found in Fal's tagged billing records. Never a retry key.
            extra = {"X-Fal-Tags": one_clip_tag(operation_id)}
        elif operation_id is not None or duration_s is not None:
            raise ValueError("Operation tagging is one-clip only")
        result = self._request(
            "POST",
            url,
            extra_headers=extra,
            json=one_clip_body(prompt, duration_s) if self.one_clip else {"prompt": prompt},
        )

        if not result.get("request_id"):
            raise RenderProviderError(
                "Fal submission did not return a request ID",
                error_code="provider_invalid_response",
            )

        for key in ("status_url", "response_url"):
            if result.get(key):
                validate_queue_url(result[key])

        if self.one_clip:
            validate_one_clip_submission(result)
        return result

    def status(self, status_url, *, timeout=None):
        return self._request(
            "GET",
            validate_queue_url(status_url),
            timeout=timeout,
        )

    def result(self, response_url, *, timeout=None):
        return self._request(
            "GET",
            validate_queue_url(response_url),
            timeout=timeout,
        )


def extract_video_url(result):
    """
    Extract a video URL without downloading it.

    Result schemas vary between models. This supports
    the common Fal result.video.url structure.
    """
    if not isinstance(result, dict):
        raise ValueError("Video result must be a JSON object")

    video = result.get("video")

    if not isinstance(video, dict):
        raise RenderProviderError(
            "Video result missing video object",
            error_code="provider_invalid_response",
        )

    url = video.get("url")

    if not isinstance(url, str):
        raise RenderProviderError(
            "Video result missing URL",
            error_code="provider_invalid_response",
        )

    parsed = urlparse(url)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise RenderProviderError(
            "Invalid video result URL",
            error_code="provider_invalid_response",
        )

    return url


ONE_CLIP_MODEL = "wan/v2.6/text-to-video"


def one_clip_body(prompt, duration_s=None):
    from duration_policy import STUDIO_DURATIONS
    seconds = 5 if duration_s is None else duration_s  # legacy pilot only
    if type(seconds) is not int or seconds not in STUDIO_DURATIONS:
        raise ValueError("Unsupported one-clip duration")
    prompt = validate_prompt(prompt)
    if len(prompt) > 1500:
        raise ValueError("One-clip prompt exceeds profile")
    return {"prompt": prompt, "duration": str(seconds), "resolution": "720p",
            "aspect_ratio": "16:9", "enable_safety_checker": True,
            "enable_prompt_expansion": False, "multi_shots": False}


def happywan_body(prompt, duration_s):
    """The one HappyWan text-to-video body this system sends (Fal schema read 12-26-2026): 720p, 16:9,
    sound on, Fal's safety check on, ``duration`` a whole number. Every price-relevant field is explicit."""
    from duration_policy import HAPPYWAN_READABLE
    if type(duration_s) is not int or duration_s not in HAPPYWAN_READABLE:
        raise ValueError("Unsupported HappyWan duration")
    if type(prompt) is not str or not prompt.strip() or len(prompt) > 10_000:
        raise ValueError("HappyWan prompt exceeds profile")
    return {"prompt": prompt, "duration": duration_s, "resolution": "720p", "aspect_ratio": "16:9",
            "audio": True, "enable_safety_checker": True}


MAX_REFERENCE_IMAGES = 4


def happywan_reference_body(prompt, duration_s, image_urls):
    """5.4: the one HappyWan reference-to-video body this system sends (Fal schema read 12-29-2026). The same
    explicit price fields as text-to-video. Reference video is billed by Fal, so neither it nor reference
    audio has a place here; the ledger's shape refuses both by name."""
    from duration_policy import HAPPYWAN_OFFERED
    if type(duration_s) is not int or duration_s not in HAPPYWAN_OFFERED:
        raise ValueError("Unsupported HappyWan duration")
    if (type(image_urls) not in (list, tuple) or not 1 <= len(image_urls) <= MAX_REFERENCE_IMAGES
            or not all(type(u) is str and u.startswith("https://") and len(u) <= 300 for u in image_urls)
            or len(set(image_urls)) != len(image_urls)):
        raise ValueError("Unsupported reference images")
    return {**happywan_body(prompt, duration_s), "reference_image_urls": list(image_urls)}


ONE_CLIP_TAG_KEY = "vr-op"


def one_clip_tag(operation_id):
    from uuid import UUID
    try:
        if str(UUID(operation_id)) != operation_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError("One-clip operation identity required") from None
    return ONE_CLIP_TAG_KEY + "=" + operation_id


def one_clip_urls(request_id):
    from uuid import UUID
    try:
        if str(UUID(request_id)) != request_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid one-clip request identity") from None
    root = "https://queue.fal.run/wan/v2.6/requests/" + request_id
    return root + "/status", root


def validate_one_clip_submission(result):
    status_url, response_url = one_clip_urls(result.get("request_id"))
    if (result.get("status_url") != status_url or result.get("response_url") != response_url
            or result.get("status") not in {"IN_QUEUE", "IN_PROGRESS", "COMPLETED"}):
        raise ValueError("One-clip queue binding rejected")
