from typing import Any, Dict, List, Mapping, Optional, Sequence, Union, Literal, cast
import keyword
import os
import json
import base64
import re
import tiktoken
from openai import OpenAI
from openai import NotFoundError
from markitdown import MarkItDown

import docassemble.base.util
from docassemble.base.util import (
    get_config,
    log,
    define,
    DAList,
    DAObject,
    DADict,
    DAFile,
    DAFileList,
    DALazyTemplate,
    get_config,
    language_name,
    space_to_underscore,
)

__all__ = [
    "chat_completion",
    "extract_fields_from_text",
    "match_goals_from_text",
    "classify_text",
    "synthesize_user_responses",
    "define_fields_from_dict",
    "GoalSatisfactionList",
    "GoalOrientedQuestionList",
    "IntakeQuestionList",
    "extract_fields_from_file",
    "translate_text",
    "list_available_models",
    "get_available_models",
    "get_first_available_model_set",
    "detect_model_family",
    "get_available_model_families",
    "get_first_small_model",
    "get_default_model",
]

if os.getenv("OPENAI_API_KEY"):
    # Allow custom base_url from configuration even when using OPENAI_API_KEY from the environment
    base_url = get_config("open ai", {}).get("base url") or get_config(
        "openai base url"
    )
    if base_url:
        client: Optional[OpenAI] = OpenAI(base_url=base_url)
    else:
        client = OpenAI()
elif get_config("open ai") or get_config("openai api key"):
    api_key = get_config("open ai", {}).get("key") or get_config("openai api key")
    base_url = (
        get_config("open ai", {}).get("base url")
        or get_config("openai base url")
        or "https://api.openai.com/v1/"
    )
    client = OpenAI(api_key=api_key, base_url=base_url)
else:
    client = None

always_reserved_names = set(
    docassemble.base.util.__all__
    + list(keyword.kwlist)
    + list(dir(__builtins__))
    + [
        "_attachment_email_address",
        "_attachment_include_editable",
        "_back_one",
        "_checkboxes",
        "_datatypes",
        "_email_attachments",
        "_files",
        "_question_number",
        "_question_name",
        "_save_as",
        "_success",
        "_the_image",
        "_track_location",
        "_tracker",
        "_varnames",
        "_internal",
        "nav",
        "session_local",
        "device_local",
        "user_local",
        "url_args",
        "role_needed",
        "x",
        "i",
        "j",
        "k",
        "l",
        "m",
        "n",
        "role",
        "speak_text",
        "track_location",
        "multi_user",
        "menu_items",
        "allow_cron",
        "incoming_email",
        "role_event",
        "cron_hourly",
        "cron_daily",
        "cron_weekly",
        "cron_monthly",
        "_internal",
        "allow_cron",
        "cron_daily",
        "cron_hourly",
        "cron_monthly",
        "cron_weekly",
        "caller",
        "device_local",
        "loop",
        "incoming_email",
        "menu_items",
        "multi_user",
        "nav",
        "role_event",
        "role_needed",
        "row_index",
        "row_item",
        "self",
        "session_local",
        "speak_text",
        "STOP_RENDERING",
        "track_location",
        "url_args",
        "user_local",
        "user_dict",
        "allow_cron",
    ]
)

DEFAULT_MODEL_SETS: Dict[str, List[List[str]]] = {
    "small": [
        ["gpt-6-luna"],
        ["gpt-5.6-luna"],
        ["gpt-4.1-nano", "gpt-4o-mini"],
        ["o4-mini", "o3-mini", "gpt-4o-mini"],
        ["claude-3-5-haiku", "claude-3-haiku"],
        ["gemini-2.5-flash-lite", "gemini-2.5-flash"],
    ],
    "medium": [
        ["gpt-5.6-terra"],
        ["gpt-6.1-terra", "gpt-4.1-mini", "gpt-4o"],
        ["o3", "gpt-4o"],
        ["claude-3-7-sonnet", "claude-3-5-sonnet"],
        ["gemini-2.5-flash"],
    ],
    "large": [
        ["gpt-5.6-sol"],
        ["gpt-6.2-sol", "gpt-4.1", "gpt-4o"],
        ["o1", "o1-preview", "gpt-4o"],
        ["claude-3-7-sonnet", "claude-3-opus"],
        ["gemini-2.5-pro"],
    ],
}

MODEL_TYPE_FALLBACKS = {
    "small": "gpt-6-luna",
    "medium": "gpt-6.1-terra",
    "large": "gpt-6.2-sol",
}

DEFAULT_SMALL_MODEL_KEYWORDS = [
    "luna",
    "nano",
    "mini",
    "small",
    "lite",
    "haiku",
    "turbo",
    "fast",
]

MODEL_FAMILY_PATTERNS: Dict[str, List[str]] = {
    # Provider-first grouping so users can reason across mixed endpoints.
    "openai": [
        r"^gpt",
        r"^o[0-9]",
        r"^chatgpt",
        r"^codex",
        r"^text-embedding",
        r"^whisper",
        r"^tts",
        r"^omni",
    ],
    "google": [r"gemini", r"^models/gemini", r"google"],
    "anthropic": [r"claude", r"anthropic"],
    "mistral": [r"mistral", r"mixtral", r"codestral", r"ministral"],
    "qwen": [r"qwen"],
    "deepseek": [r"deepseek"],
    "meta": [r"llama", r"meta-llama", r"\bl[0-9]{1,2}m?a?\b"],
}


def _extract_model_id(model: Any) -> Optional[str]:
    """Extract a model ID from OpenAI model objects or dictionaries."""
    model_id = getattr(model, "id", None)
    if isinstance(model_id, str):
        return model_id
    if isinstance(model, dict):
        dict_id = model.get("id")
        if isinstance(dict_id, str):
            return dict_id
    return None


def list_available_models(openai_client: Optional[OpenAI] = None) -> List[str]:
    """
    Return model IDs available on the configured OpenAI-compatible provider.

    Example:
    With the provider configured on the server, list model IDs:

    **Input (interview YAML)**

    ```yaml
    code: |
      available_models = list_available_models()
    ```
    """
    if not openai_client:
        openai_client = client

    if not openai_client:
        log("Warning: No OpenAI client available to fetch models list.")
        return []

    try:
        models_list = openai_client.models.list()
        available_models: List[str] = []
        seen: set = set()
        for model in models_list:
            model_id = _extract_model_id(model)
            if not model_id:
                continue
            normalized = model_id.lower()
            if normalized in seen:
                continue
            seen.add(normalized)
            available_models.append(model_id)
        return available_models
    except Exception as e:
        log(f"Error retrieving models list from OpenAI endpoint: {e}")
        return []


def get_available_models(
    candidate_models: List[str],
    openai_client: Optional[OpenAI] = None,
    available_models: Optional[List[str]] = None,
) -> List[str]:
    """
    Return candidate model names that exist on the configured provider.

    Matching is case-insensitive, and results preserve the order from
    ``candidate_models``.

    Example:
    Using illustrative provider IDs and a previously fetched list, the
    value of `matching_models` preserves candidate order and provider casing:

    **Input (interview YAML)**

    ```yaml
    code: |
      matching_models = get_available_models(
          ["MODEL-A", "model-b"], available_models=["model-a", "model-c"]
      )
    ```

    **Output**

    ```text
    ['model-a']
    ```
    """
    if available_models is None:
        available_models = list_available_models(openai_client=openai_client)

    normalized_map = {model_id.lower(): model_id for model_id in available_models}
    matched_models: List[str] = []
    for model_name in candidate_models:
        match = normalized_map.get(model_name.lower())
        if match:
            matched_models.append(match)
    return matched_models


def _normalize_model_sets(model_sets: Any) -> List[List[str]]:
    """Normalize input into a list of model-name lists."""
    if not isinstance(model_sets, list):
        return []
    if model_sets and all(isinstance(item, str) for item in model_sets):
        return [model_sets]

    normalized: List[List[str]] = []
    for entry in model_sets:
        if isinstance(entry, list):
            filtered = [model for model in entry if isinstance(model, str)]
            if filtered:
                normalized.append(filtered)
    return normalized


def get_first_available_model_set(
    preferred_model_sets: List[List[str]],
    openai_client: Optional[OpenAI] = None,
    require_full_set: bool = True,
    return_partial_if_needed: bool = True,
    fallback_to_first_small_model: bool = True,
) -> List[str]:
    """
    Return the first usable model set from a prioritized list.

    Args:
        preferred_model_sets: Ordered fallback list of model sets. Each inner list
            is a preferred set for a family or provider.
        openai_client: Optional client override.
        require_full_set: If True, a set is selected only when every model in that
            set is available; if False, any non-empty intersection is accepted.
        return_partial_if_needed: If True and no full set is found, returns the
            first non-empty subset encountered.
        fallback_to_first_small_model: If True and no subset is found, returns
            ``[get_first_small_model(...)]`` when available.

    Example:
    With `preferred_model_sets` containing your ordered lists of provider
    model IDs, select the first usable group:

    **Input (interview YAML)**

    ```yaml
    code: |
      selected_models = get_first_available_model_set(
          preferred_model_sets, require_full_set=False
      )
    ```
    """
    normalized_sets = _normalize_model_sets(preferred_model_sets)
    available_models = list_available_models(openai_client=openai_client)
    first_partial_match: List[str] = []
    for model_set in normalized_sets:
        available = get_available_models(model_set, available_models=available_models)
        if require_full_set and len(available) == len(model_set):
            return available
        if not require_full_set and available:
            return available
        if return_partial_if_needed and not first_partial_match and available:
            first_partial_match = available

    if return_partial_if_needed and first_partial_match:
        return first_partial_match

    if fallback_to_first_small_model:
        small_model = get_first_small_model(openai_client=openai_client)
        if small_model:
            return [small_model]

    return []


def detect_model_family(model_name: str) -> str:
    """
    Infer provider family from a model name.

    Returns values like ``openai``, ``google``, ``anthropic``, ``mistral``,
    ``qwen``, ``deepseek``, or ``meta`` when patterns match.

    Example:
    Using an illustrative model ID, the value of `model_family` shows
    the family recognized by the name pattern; this does not query availability:

    **Input (interview YAML)**

    ```yaml
    code: |
      model_family = detect_model_family("gpt-example")
    ```

    **Output**

    ```text
    openai
    ```
    """
    lowered = model_name.lower()
    for family, patterns in MODEL_FAMILY_PATTERNS.items():
        if any(re.search(pattern, lowered) for pattern in patterns):
            return family

    # Fallback to first token for unknown provider families.
    match = re.split(r"[-_.:/]", lowered, maxsplit=1)
    return match[0] if match and match[0] else "unknown"


def get_available_model_families(
    openai_client: Optional[OpenAI] = None,
) -> Dict[str, List[str]]:
    """
    Group available models by detected family.

    Example:
    Group the configured provider’s available models by family:

    **Input (interview YAML)**

    ```yaml
    code: |
      model_families = get_available_model_families()
    ```
    """
    families: Dict[str, List[str]] = {}
    for model_name in list_available_models(openai_client=openai_client):
        family = detect_model_family(model_name)
        families.setdefault(family, []).append(model_name)
    return families


def get_first_small_model(
    openai_client: Optional[OpenAI] = None,
    keywords: Optional[List[str]] = None,
) -> Optional[str]:
    """
    Get the first available small/lite model from an OpenAI-compatible endpoint.

    Queries the models endpoint and returns the first matching model in endpoint
    order. Built-in keywords match complete separator-delimited segments, so
    "mini" does not match "gemini" and "luna" does not match "lunaris". With
    built-in keywords, terra and sol models are excluded even when their names
    contain "fast" or "turbo". Custom keyword lists override these exclusions.

    Args:
        openai_client (Optional[OpenAI]): An OpenAI client object. If None, uses the global client.
        keywords (Optional[List[str]]): Keywords to filter model names. If None,
            uses the "open ai" configuration's "small model keywords" list, then
            defaults to luna, nano, mini, small, lite, haiku, turbo, and fast.
            An explicit list overrides configuration. An empty argument or config
            list disables matches. Matching is case-insensitive. Custom keywords
            retain legacy substring matching, except luna/terra/sol, which always
            match complete segments.

    For example, teach a deployment an additional small-model name:

    ```yaml
    open ai:
        small model keywords: [luna, nano, mini, small, lite, haiku, turbo, fast, tiny]
    ```

    Returns:
        str: The ID of the first matching small model, or None if no models match or no client is available.

    Example:
    Select an available small model. The result may be None if none match:

    **Input (interview YAML)**

    ```yaml
    code: |
      small_model = get_first_small_model()
    ```
    """
    use_default_keywords = False
    if keywords is None:
        open_ai_config = get_config("open ai", {}) or {}
        configured_keywords = (
            open_ai_config.get("small model keywords")
            if isinstance(open_ai_config, dict)
            else None
        )
        if isinstance(configured_keywords, list) and all(
            isinstance(keyword, str) for keyword in configured_keywords
        ):
            keywords = configured_keywords
        else:
            keywords = DEFAULT_SMALL_MODEL_KEYWORDS
            use_default_keywords = True

    keywords_lower = [k.lower() for k in keywords if k]
    available_models = list_available_models(openai_client=openai_client)
    for model_id in available_models:
        lowered = model_id.lower()
        segments = re.split(r"[-_.:/]", lowered)
        if use_default_keywords and {"terra", "sol"}.intersection(segments):
            continue
        if any(
            (
                keyword in segments
                if use_default_keywords or keyword in {"luna", "terra", "sol"}
                else keyword in lowered
            )
            for keyword in keywords_lower
        ):
            return model_id
    log(
        "Warning: No small model matched keywords "
        f"{keywords!r}. Available models ({len(available_models)} total, first 20): "
        f"{available_models[:20]!r}"
    )
    return None


def get_default_model(
    model_type: str = "small",
    openai_client: Optional[OpenAI] = None,
) -> str:
    """
    Get the default model to use for LLM operations.

    Checks the Docassemble configuration for a default model in this order:
    1. open ai -> default model
    2. openai default model

    If no configuration is found, returns the first small model from the endpoint,
    falling back to a sensible hardcoded default if that's also unavailable.

    This allows users to override model selection globally in their config:

    ```yaml
    open ai:
        default model: gpt-6-luna
    ```

    or alternatively:

    ```yaml
    openai default model: gpt-6-luna
    ```

    Args:
        model_type (str): Type of model to retrieve, such as "small", "medium", or "large".
            Other values may be supported via configuration; unknown types fall back
            to the "small" model-type fallback.
        openai_client (Optional[OpenAI]): Client to use for model discovery.
            If omitted, uses the configured global client.

    Returns:
        str: The model ID to use for LLM operations.

    Example:
    Select a model using the server’s configuration and available models:

    **Input (interview YAML)**

    ```yaml
    code: |
      draft_model = get_default_model(model_type="small")
    ```
    """
    open_ai_config = get_config("open ai", {}) or {}
    normalized_model_type = (model_type or "small").lower()

    # Check configuration first
    config_model = (
        open_ai_config.get(f"default {normalized_model_type} model")
        or get_config(f"openai default {normalized_model_type} model")
        or open_ai_config.get("default model")
        or get_config("openai default model")
    )

    if config_model:
        return config_model

    # Try configured model sets first, then built-in fallbacks.
    model_sets_config = open_ai_config.get("model sets")
    if isinstance(model_sets_config, dict):
        raw_model_sets = model_sets_config.get(normalized_model_type, [])
    elif isinstance(model_sets_config, list):
        raw_model_sets = model_sets_config
    else:
        raw_model_sets = []
    configured_model_sets = _normalize_model_sets(raw_model_sets)
    default_model_sets = DEFAULT_MODEL_SETS.get(normalized_model_type, [])

    selected_set = get_first_available_model_set(
        configured_model_sets + default_model_sets,
        openai_client=openai_client,
        require_full_set=True,
        fallback_to_first_small_model=normalized_model_type == "small",
    )
    if selected_set:
        return selected_set[0]

    return MODEL_TYPE_FALLBACKS.get(
        normalized_model_type, MODEL_TYPE_FALLBACKS["small"]
    )


# Conservative per-image upper bounds for OpenAI vision tokenization.  Actual
# usage depends on the image dimensions, but using the model's maximum prevents
# max_input_tokens from being bypassed without downloading remote image URLs.
IMAGE_TOKEN_ESTIMATES = {
    "gpt-4o-mini": {"low": 2833, "high": 48169},
    "gpt-4o": {"low": 85, "high": 1445},
    "gpt-4.1-mini": {"low": 9954, "high": 9954},
    "gpt-4.1-nano": {"low": 3779, "high": 3779},
    "gpt-4.1": {"low": 85, "high": 1445},
}
IMAGE_TOKEN_ESTIMATE_UNKNOWN = 73800


def _message_text(message: Mapping[str, Any]) -> str:
    """Return a message's text, whether its content is a string or parts."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, Mapping) and part.get("type") == "text"
        )
    return str(content or "")


def _image_token_estimate(model: str, detail: Optional[str]) -> int:
    """Return a conservative token upper bound for one image."""
    model_name = model.lower()
    estimates = next(
        (
            values
            for prefix, values in IMAGE_TOKEN_ESTIMATES.items()
            if model_name == prefix or model_name.startswith(f"{prefix}-")
        ),
        None,
    )
    if estimates is None:
        # The API rejects patch-based images above 30,000 patches. Applying
        # the largest published model multiplier (2.46) gives a safe fallback
        # for models whose sizing rules are not known here.
        return IMAGE_TOKEN_ESTIMATE_UNKNOWN
    return estimates["low" if detail == "low" else "high"]


def _messages_image_token_estimate(
    messages: Sequence[Mapping[str, Any]], model: str
) -> int:
    """Estimate all image parts, respecting each part's requested detail."""
    total = 0
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, Mapping) and part.get("type") == "image_url":
                image_url = part.get("image_url")
                detail = (
                    image_url.get("detail") if isinstance(image_url, Mapping) else None
                )
                total += _image_token_estimate(model, detail)
    return total


def _moderation_input(messages: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Convert chat messages into OpenAI's multimodal moderation input."""
    text = str(
        [
            {"role": message.get("role", ""), "content": _message_text(message)}
            for message in messages
        ]
    )
    moderation_input: List[Dict[str, Any]] = [{"type": "text", "text": text}]
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, Mapping) or part.get("type") != "image_url":
                continue
            image_url = part.get("image_url")
            if isinstance(image_url, Mapping) and isinstance(image_url.get("url"), str):
                moderation_input.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": image_url["url"]},
                    }
                )
    return moderation_input


def _as_image_url(image: Union[DAFile, str, bytes]) -> str:
    """Normalise an image into something the chat endpoint will accept.

    Args:
        image: The image to normalise.  Accepted forms are:

            * **``DAFile``** – a Docassemble file object; the raw bytes are read
              from ``image.path()`` and then processed as if they had been
              passed directly.
            * **``bytes``** – raw image bytes; the media type is sniffed from the
              magic number (JPEG, PNG, GIF, or WEBP).
            * **``str``** – either a ``data:`` URI or an ``http(s)://`` URL,
              both of which are passed through unchanged.

    Returns:
        A string that the OpenAI chat endpoint will accept as an image URL:
        either a ``data:<media-type>;base64,<payload>`` URI (for byte inputs)
        or the original URL / data-URI string.

    Raises:
        ValueError: If the bytes do not match a recognised image magic number,
            or if the string is not a ``data:`` URI or an ``http(s)://`` URL.
    """
    if isinstance(image, DAFile):
        with open(image.path(), "rb") as fh:
            image = fh.read()
    if isinstance(image, bytes):
        if image[:3] == b"\xff\xd8\xff":
            media_type = "image/jpeg"
        elif image[:8] == b"\x89PNG\r\n\x1a\n":
            media_type = "image/png"
        elif image[:6] in (b"GIF87a", b"GIF89a"):
            media_type = "image/gif"
        elif image[:4] == b"RIFF" and image[8:12] == b"WEBP":
            media_type = "image/webp"
        else:
            raise ValueError(
                "Unrecognised image format: the byte stream does not match any "
                "supported magic number (JPEG, PNG, GIF, WEBP)."
            )
        return f"data:{media_type};base64,{base64.b64encode(image).decode('ascii')}"
    text = str(image)
    if text.startswith(("data:", "http://", "https://")):
        return text
    raise ValueError(
        "An image must be a DAFile, raw bytes, a data: URI, or an http(s) URL, "
        f"not {text[:40]!r}"
    )


def _attach_images(
    messages: List[Dict[str, Any]],
    images: Sequence[Union[DAFile, str, bytes]],
    image_detail: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Turn the last user message into a multimodal one carrying the images.

    Callers keep writing ordinary string-content messages; only the message the
    images belong to changes shape, and only when images are supplied.
    """
    if not images:
        return messages
    attached = [dict(message) for message in messages]
    target = next(
        (
            index
            for index in range(len(attached) - 1, -1, -1)
            if attached[index].get("role") == "user"
        ),
        None,
    )
    if target is None:
        attached.append({"role": "user", "content": ""})
        target = len(attached) - 1
    existing = attached[target].get("content")
    if isinstance(existing, list):
        parts: List[Dict[str, Any]] = list(existing)
    else:
        parts = [{"type": "text", "text": str(existing or "")}]
    for image in images:
        image_url: Dict[str, Any] = {"url": _as_image_url(image)}
        if image_detail:
            image_url["detail"] = image_detail
        parts.append({"type": "image_url", "image_url": image_url})
    attached[target]["content"] = parts
    return attached


def _is_thinking_model(model: str) -> bool:
    """Whether a model only accepts the default temperature.

    OpenAI's reasoning models reject any temperature but the default and take
    `reasoning_effort` instead. That covers o1, o3, and every GPT model from
    gpt-5 on (gpt-5, gpt-5.6-luna, gpt-6-luna, ...), so the GPT check reads the
    major version rather than listing each one.

    Args:
        model (str): the model name, e.g. "gpt-6-luna".

    Returns:
        bool: True if the model is a thinking model.
    """
    if any(model.startswith(prefix) for prefix in ["o1", "o3"]):
        return True
    gpt = re.match(r"gpt-(\d+)", model)
    return gpt is not None and int(gpt.group(1)) >= 5


def chat_completion(
    system_message: Optional[str] = None,
    user_message: Optional[str] = None,
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    temperature: float = 0.5,
    json_mode=False,
    model: Optional[str] = None,
    messages: Optional[List[Dict[str, str]]] = None,
    skip_moderation: bool = True,
    openai_base_url: Optional[str] = None,  # "https://api.openai.com/v1/",
    max_output_tokens: Optional[int] = None,
    max_input_tokens: Optional[int] = None,
    reasoning_effort: Optional[Literal["minimal", "low", "medium", "high"]] = None,
    images: Optional[Sequence[Union[DAFile, str, bytes]]] = None,
    image_detail: Optional[Literal["low", "high", "auto"]] = None,
) -> Union[List[Any], Dict[str, Any], str]:
    """
    A light wrapper on the OpenAI chat endpoint.

    Includes support for token limits, minimal error handling, and moderation.

    Args:
        system_message (str): The role the chat engine should play
        user_message (str): The message (data) from the user
        openai_client (Optional[OpenAI]): An OpenAI client object, optional. When supplied,
            its endpoint and credentials take precedence over openai_api, openai_base_url,
            and configuration. If omitted, select or construct a client from those settings.
        openai_api (Optional[str]): the API key for an OpenAI client, optional. If provided
            without openai_client, a new OpenAI client will be created.
        temperature (float): The temperature to use for the GPT API
        json_mode (bool): Whether to use JSON mode for the GPT API. Requires the word `json` in the system message, but will add if you omit it.
        model (str): The model to use for the GPT API. If not provided, uses the configured default model or the first available small model.
        messages (Optional[List[Dict[str, str]]]): A list of messages to send to the chat engine. If provided, system_message and user_message will be ignored.
        skip_moderation (bool): Whether to skip the OpenAI moderation step, which may save seconds but risks banning your account. Only enable when you have full control over the inputs.
        openai_base_url (Optional[str]): The base URL for the OpenAI API when no client is
            supplied. Defaults to configuration or "https://api.openai.com/v1/".
        max_output_tokens (Optional[int]): The maximum number of tokens to return from the API. Defaults to 16380.
        max_input_tokens (Optional[int]): The maximum number of tokens to send to the API. Defaults to 128000.
        reasoning_effort (Optional[Literal["minimal", "low", "medium", "high"]]) = None: The reasoning effort to use for thinking models. Defaults to value provided in the configuration or "low".
        images (Optional[Sequence[Union[DAFile, str, bytes]]]): Images to send alongside the
            text. Each image may be:

            * a ``DAFile`` – the bytes are read from ``image.path()``;
            * raw ``bytes`` – the media type is sniffed from the magic number
              (JPEG, PNG, GIF, WEBP);
            * a ``str`` – either a ``data:`` URI or an ``http(s)://`` URL.

            The last user message becomes multimodal; every other message is
            untouched.  Sending pixels to a third party is a decision, so this
            is opt-in and never inferred.
        image_detail (Optional[Literal["low", "high", "auto"]]): The detail level to
            request for each image. "low" is markedly cheaper and is enough to say
            what a logo or a seal is.

    Returns:
        A string with the response from the API endpoint or JSON data if json_mode is True

    Example:
    After gathering `incident_description`, generate text in a code block
    and display `draft_summary` on a review screen. Generated wording varies:

    **Input (interview YAML)**

    ```yaml
    code: |
      draft_summary = chat_completion(
          system_message="Summarize the supplied text in plain language. Do not add facts.",
          user_message=incident_description,
      )
    ```
    """
    if not reasoning_effort:
        reasoning_effort = get_config("open ai", {}).get("reasoning effort") or "low"

    if openai_client is not None:
        openai_base_url = str(openai_client.base_url)
    elif not openai_base_url:
        openai_base_url = (
            get_config("open ai", {}).get("base url")
            or get_config("openai base url")
            or "https://api.openai.com/v1/"
        )

    if (
        messages
        and json_mode
        and not any("json" in _message_text(message).lower() for message in messages)
    ):
        log(
            f"Warning: None of the messages contain the word 'json' but json_mode is set to True. Adding 'json' silently"
        )
        messages.append(
            {"role": "system", "content": "Respond only with a JSON object"}
        )

    if not messages:
        assert isinstance(system_message, (str, DALazyTemplate))
        assert isinstance(user_message, (str, DALazyTemplate))
        messages = [
            {"role": "system", "content": str(system_message)},
            {"role": "user", "content": str(user_message)},
        ]

    if images:
        # Only the message the images belong to changes shape, and only here.
        messages = _attach_images(list(messages), images, image_detail)

    if openai_client is None:
        if openai_api:
            openai_base_url = openai_base_url or "https://api.openai.com/v1/"
            openai_client = OpenAI(api_key=openai_api, base_url=openai_base_url)
        else:
            # If a custom base_url is provided but no api_key, try to get api_key from environment or config
            if openai_base_url and openai_base_url != "https://api.openai.com/v1/":
                api_key = (
                    os.getenv("OPENAI_API_KEY")
                    or get_config("open ai", {}).get("key")
                    or get_config("openai api key")
                )
                if api_key:
                    openai_client = OpenAI(api_key=api_key, base_url=openai_base_url)
                else:
                    openai_client = client
            else:
                openai_client = client

    if openai_client is None:
        raise Exception(
            "You need to pass an OpenAI client or API key to use this function, or the API key needs to be set in the environment or Docassemble configuration. Try adding a new section in your global config that looks like this:\n\nopen ai:\n    key: sk-..."
        )

    if not model:
        model = get_default_model(openai_client=openai_client)

    try:
        encoding = tiktoken.encoding_for_model(model)
    except:
        # We can try encoding for gpt-4o because it seems like OpenAI isn't really changing the encoding anymore
        encoding = tiktoken.encoding_for_model("gpt-4o")

    # Do not tokenize base64 as text. Image tokens depend on the model and
    # detail level, so use conservative model-specific upper bounds instead.
    text_only = [
        {"role": message.get("role", ""), "content": _message_text(message)}
        for message in messages
    ]
    token_count = len(encoding.encode(str(text_only))) + _messages_image_token_estimate(
        messages, model
    )

    # Set the max tokens to a reasonable default if not provided. This is reasonable for current models. The ones with smaller limits are mostly
    # obsolete now

    if model == "gpt-4" or (
        model and (model.startswith("gpt-4-") or model.startswith("gpt-3.5"))
    ):
        max_output_tokens = max_output_tokens or 4096
        max_input_tokens = max_input_tokens or 32768
    else:
        max_output_tokens = max_output_tokens or 16380
        max_input_tokens = max_input_tokens or 128000

    if token_count > max_input_tokens:
        raise Exception(
            f"Input to OpenAI is too long ({ token_count } tokens). Maximum is {max_input_tokens} tokens."
        )

    if not skip_moderation and openai_base_url == "https://api.openai.com/v1/":
        # Currently only checking if we're using the OpenAI endpoint
        moderation_response = openai_client.moderations.create(
            model="omni-moderation-latest",
            input=cast(Any, _moderation_input(messages)),
        )
        if moderation_response.results[0].flagged:
            raise Exception(
                f"OpenAI moderation error: { moderation_response.results[0] }"
            )

    # Thinking models (o1, o3, gpt-5 and later) don't support temperature parameter
    is_thinking_model = _is_thinking_model(model)

    # Build completion parameters based on model type
    if is_thinking_model:
        if (
            model.startswith(("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"))
            and reasoning_effort == "minimal"
        ):
            reasoning_effort = "low"
        # Thinking models don't support temperature but do support reasoning_effort
        if json_mode:
            response = openai_client.chat.completions.create(  # type: ignore[call-overload]
                model=model,
                messages=messages,  # type: ignore[arg-type]
                response_format={"type": "json_object"},
                max_completion_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
            )
        else:
            response = openai_client.chat.completions.create(  # type: ignore[call-overload]
                model=model,
                messages=messages,  # type: ignore[arg-type]
                max_completion_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
            )
    else:
        # Regular models support temperature but not reasoning_effort
        if json_mode:
            response = openai_client.chat.completions.create(  # type: ignore[call-overload]
                model=model,
                messages=messages,  # type: ignore[arg-type]
                response_format={"type": "json_object"},
                max_completion_tokens=max_output_tokens,
                temperature=temperature,
            )
        else:
            response = openai_client.chat.completions.create(  # type: ignore[call-overload]
                model=model,
                messages=messages,  # type: ignore[arg-type]
                max_completion_tokens=max_output_tokens,
                temperature=temperature,
            )

    # check finish reason
    if response.choices[0].finish_reason != "stop":
        raise Exception(
            f"OpenAI did not finish processing the document. Finish reason: {response.choices[0].finish_reason}"
        )

    if json_mode:
        assert isinstance(response.choices[0].message.content, str)
        # log(f"JSON response is { response.choices[0].message.content }")
        return json.loads(response.choices[0].message.content)
    else:
        # log(f"Response is { response.choices[0].message.content }")
        return response.choices[0].message.content


def extract_fields_from_text(
    text: str,
    field_list: Dict[str, str],
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    temperature: float = 0,
    model: Optional[str] = None,
    reasoning_effort: Optional[Literal["minimal", "low", "medium", "high"]] = "low",
) -> Dict[str, Any]:
    """
    Extracts fields from text.

    Args:
        text (str): The text to extract fields from
        field_list (Dict[str, str]): A list of fields to extract, with the key being the field name and the value being a description of the field
        openai_client (Optional[OpenAI]): An OpenAI client object. Defaults to None.
        openai_api (Optional[str]): An OpenAI API key. Defaults to None.
        temperature (float): The temperature to use for the OpenAI API. Defaults to 0.
        model (str): The model to use for the OpenAI API. If not provided, uses the configured default model or the first available small model.
        reasoning_effort (Optional[Literal["minimal", "low", "medium", "high"]]): The reasoning effort to use for the LLM. Defaults to "low".

    Returns:
        dict: A dictionary of fields extracted from the text

    Example:
    With `uploaded_text` containing the text of a letter, extract values
    for a review screen:

    **Input (interview YAML)**

    ```yaml
    code: |
      extracted_fields = extract_fields_from_text(
          uploaded_text,
          {"sender_name": "The sender’s full name", "letter_date": "The date on the letter"},
      )
    ```
    """
    system_message = f"""
    Extract the list of fields from the text supplied by the user.

    ```
    {repr(field_list)}
    ```

    If a field cannot be defined from the text, omit it from the JSON response.
    """

    result = chat_completion(
        system_message=system_message,
        user_message=text,
        model=model,
        openai_client=openai_client,
        openai_api=openai_api,
        temperature=temperature,
        json_mode=True,
        reasoning_effort=reasoning_effort,
    )
    assert isinstance(result, dict)
    return result


def extract_fields_from_file(
    the_file: Union[DAFile, DAFileList],
    field_list: Dict[str, str],
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    model: Optional[str] = None,
    reasoning_effort: Optional[Literal["minimal", "low", "medium", "high"]] = "low",
    llm_hint: Optional[str] = "",
    process_pdfs_with_ai: bool = True,
    ocr_images_and_pdfs: bool = False,
    ocr_use_google: Optional[bool] = False,
    openai_base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Extracts data (in the form of a list of expected fields) from a file using an LLM.

    When the file is a PDF, relies on the OpenAI vision API to interpret the document.
    Note that this may increase cost, but will also improve accuracy.

    If it is another file type that is convertible by Markitdown, it uses Markitdown to
    convert the file to text first.

    Can be combined with define_fields_from_dict to populate Docassemble fields.

    You can provide a hint to the LLM if it would help with data extraction. For example:
    "the document ID is usually found near the top right of the first page."

    You should normally call this function in the background as it may take some time to run,
    especially when ocr_images_and_pdfs is True.

    Args:
        the_file (Union[DAFile, DAFileList]): The file to extract fields from
        field_list (Dict[str, str]): A list of fields to extract, with the key being the field name and the value being a description of the field
        openai_client (Optional[OpenAI]): An OpenAI client object. Defaults to None.
        openai_api (Optional[str]): An OpenAI API key. Defaults to None.
        model (str): The model to use for the OpenAI API. If not provided, uses the configured default model or the first available small model.
        reasoning_effort (Optional[Literal["minimal", "low", "medium", "high"]]): The reasoning effort to use for the LLM. Defaults to "low".
        llm_hint (Optional[str]): an optional hint to improve processing the text layer with the LLM.
        process_pdfs_with_ai (bool): Whether to process PDFs with the OpenAI API (True) or convert to text first (False). Defaults to True.
        ocr_images_and_pdfs (bool): Whether to perform OCR on PDFs before processing with the OpenAI API. Defaults to False.
                                May be useful if the PDF has a text layer that is incomplete.
        ocr_use_google (Optional[bool]): whether to use Google Vision API instead of local OCR. Only applies if ocr_images_and_pdfs is True
        openai_base_url (Optional[str]): The base URL for the OpenAI API. Defaults to value provided in the configuration or "https://api.openai.com/v1/".


    Returns:
        dict: A dictionary of fields extracted from the file

    Example:
    With `uploaded_letter` gathered using `datatype: file`, extract
    values for the user to review:

    **Input (interview YAML)**

    ```yaml
    code: |
      extracted_fields = extract_fields_from_file(
          uploaded_letter,
          {"sender_name": "The sender’s full name", "letter_date": "The date on the letter"},
      )
    ```
    """
    system_message = 'You are a data extraction assistant. You return answers in JSON format, like: {"field_name": "value", "field_name2": "value2"}'

    if not llm_hint:
        llm_hint = ""

    user_message = f"""
    Extract only the list of fields below from the attached document. If the field is not present in the document, do not include it in the response.
    {llm_hint}

    ```
    {repr(field_list)}
    ```
    """

    if isinstance(the_file, DAFileList):
        the_file = the_file[0]

    # when ocr_images_and_pdfs, we can OCR image files, PDFs, and Word documents (which might have embedded images, too)
    if (
        the_file.mimetype == "application/pdf"
        or "image" in the_file.mimetype
        or the_file.mimetype
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ) and ocr_images_and_pdfs:
        # rewrites the file in place to add a text layer using Docassemble's built-in tesseract functionality
        the_file.make_ocr_pdf(use_google=ocr_use_google)

    # If we used ocr_images_and_pdfs, the mimetype will be PDF at this point
    if not the_file.mimetype == "application/pdf" or not process_pdfs_with_ai:
        md = MarkItDown()
        try:
            conversion_result = md.convert_local(the_file.path())
        except Exception as e:
            log(f"Error converting file {the_file.path()}: {e}")
            return {}

        input_text = conversion_result.text_content

        return extract_fields_from_text(
            input_text,
            field_list,
            openai_client=openai_client,
            openai_api=openai_api,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    if openai_client:
        pass
    elif openai_api:
        if not openai_base_url:
            openai_base_url = (
                get_config("open ai", {}).get("base url")
                or get_config("openai base url")
                or "https://api.openai.com/v1/"
            )
        openai_client = OpenAI(api_key=openai_api, base_url=openai_base_url)
    else:
        openai_client = client

    assert openai_client is not None, "An OpenAI client or API key must be provided."

    if not model:
        model = get_default_model(openai_client=openai_client)

    with open(the_file.path(), "rb") as f:
        file_upload = openai_client.files.create(
            file=f,
            purpose="user_data",
        )

    result = openai_client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_message},
            {
                "role": "user",
                "content": [
                    {"type": "file", "file": {"file_id": file_upload.id}},
                    {"type": "text", "text": user_message},
                ],
            },
        ],
        response_format={"type": "json_object"},
        reasoning_effort=reasoning_effort,
    )

    try:
        openai_client.files.delete(file_upload.id)
    except NotFoundError:
        log(
            f"Warning: Uploaded file not found when attempting to delete temporary file., OpenAI file id: { file_upload.id }"
        )
        pass

    assert isinstance(result.choices[0].message.content, str)
    return json.loads(result.choices[0].message.content)


def match_goals_from_text(
    question: str,
    user_response: str,
    goals: Dict[str, str],
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    temperature: float = 0,
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Reads a user's message and determines whether it meets a set of goals, with the help of an LLM.

    Args:
        question (str): The question that was asked to the user
        user_response (str): The user's response to the question
        goals (Dict[str,str]): A list of goals to extract, with the key being the goal name and the value being a description of the goal
        openai_client (Optional[OpenAI]): An OpenAI client object. Defaults to None.
        openai_api (Optional[str]): An OpenAI API key. Defaults to None.
        temperature (float): The temperature to use for the OpenAI API. Defaults to 0.
        model (str): The model to use for the OpenAI API. If not provided, uses the configured default model or the first available small model.

    Returns:
        A dictionary of fields extracted from the text

    Check whether a gathered narrative supplies the requested details:

    **Input (interview YAML)**

    ```yaml
    code: |
      matched_goals = match_goals_from_text(
          question="Describe what happened",
          user_response=incident_description,
          goals={"date": "Includes when it happened", "event": "Describes what happened"},
      )
    ```

    Example:
    Check whether a gathered narrative supplies the requested details:

    **Input (interview YAML)**

    ```yaml
    code: |
      matched_goals = match_goals_from_text(
          question="Describe what happened",
          user_response=incident_description,
          goals={"date": "Includes when it happened", "event": "Describes what happened"},
      )
    ```
    """
    system_message = f"""
    The user message represents an answer to the following question:

    ```
    { question }
    ```

    Review the answer to determine if it meets the
    following goals:

    ```
    {repr(goals)}
    ```

    Reply with a JSON object that includes only the satisfied goals in the following format:

    ```
    {{
        "goal_name": true,
    }}
    ```

    If there are no satisfied goals, return an empty dictionary.
    """
    results = chat_completion(
        system_message=system_message,
        user_message=user_response,
        model=model,
        openai_client=openai_client,
        openai_api=openai_api,
        temperature=temperature,
        json_mode=True,
    )
    assert isinstance(results, dict)
    return results


def classify_text(
    text: str,
    choices: Dict[str, str],
    default_response: str = "null",
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    temperature: float = 0,
    model: Optional[str] = None,
) -> str:
    """
    Given a text, classify it into one of the provided choices with the assistance of a large language model.

    Args:
        text (str): The text to classify
        choices (Dict[str,str]): A list of choices to classify the text into, with the key being the choice name and the value being a description of the choice
        default_response (str): The default response to return if the text cannot be classified. Defaults to "null".
        openai_client (Optional[OpenAI]): An OpenAI client object, optional. If omitted, will fall back to creating a new OpenAI client with the API key provided as an environment variable
        openai_api (Optional[str]): the API key for an OpenAI client, optional. If provided, a new OpenAI client will be created.
        temperature (float): The temperature to use for GPT. Defaults to 0.
        model (str): The model to use for the GPT API. If not provided, uses the configured default model or the first available small model.

    Returns:
        The classification of the text.

    Classify a gathered narrative into one of the supplied categories:

    **Input (interview YAML)**

    ```yaml
    code: |
      issue_category = classify_text(
          incident_description,
          choices={"housing": "Problems with a home or landlord", "employment": "Problems at work"},
          default_response="other",
      )
    ```

    Example:
    Classify a gathered narrative into one of the supplied categories:

    **Input (interview YAML)**

    ```yaml
    code: |
      issue_category = classify_text(
          incident_description,
          choices={"housing": "Problems with a home or landlord", "employment": "Problems at work"},
          default_response="other",
      )
    ```
    """
    system_prompt = f"""You are an expert annotator. Given a user's message, respond with the classification into one of the following categories:
    ```
    { repr(choices) }
    ```

    If the text cannot be classified, respond with "{ default_response }".
    """
    results = chat_completion(
        system_message=system_prompt,
        user_message=text,
        model=model,
        openai_client=openai_client,
        openai_api=openai_api,
        temperature=temperature,
        json_mode=False,
    )
    assert isinstance(results, str)
    return results


def synthesize_user_responses(
    messages: List[Dict[str, str]],
    custom_instructions: Optional[str] = "",
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    temperature: float = 0,
    model: Optional[str] = None,
    user_language: str = "en",
) -> str:
    """
    Given a first draft and a series of follow-up questions and answers, use an LLM to synthesize the user's responses
    into a single, coherent reply.

    Args:
        messages (List[Dict[str, str]]): A list of questions from the LLM and responses from the user
        custom_instructions (str): Custom instructions for the LLM to follow in constructing the synthesized response
        openai_client (Optional[OpenAI]): An OpenAI client object, optional. If omitted, will fall back to creating a new OpenAI client with the API key provided as an environment variable
        openai_api (Optional[str]): the API key for an OpenAI client, optional. If provided, a new OpenAI client will be created.
        temperature (float): The temperature to use for GPT. Defaults to 0.
        model (str): The model to use for the GPT API. If not provided, uses the configured default model or the first available small model.
        user_language (str): The language of the user that the response should be written in, in addition to English. Uses ISO 639-1 two-letter codes or ISO 639-3 three-letter codes. Defaults to "en".

    Returns:
        A synthesized response from the user.

    Example:
    Combine a gathered narrative and follow-up answer for a review screen:

    **Input (interview YAML)**

    ```yaml
    code: |
      draft_summary = synthesize_user_responses([
          {"role": "assistant", "content": "Describe what happened"},
          {"role": "user", "content": incident_description},
          {"role": "assistant", "content": "When did it happen?"},
          {"role": "user", "content": incident_date_description},
      ])
    ```
    """
    system_message = f"""You are a helpful editor engaging in a conversation with the user. You are helping a user write a response to an open-ended question.
    You will see the user's initial draft, followed by a series of questions and answers that clarified additional content to include
    in the response.

    {custom_instructions}
    """

    ending_message = """
    Now that you have helped the user add more details, synthesize the response into a single coherent answer
    to the first question. It will rephrase and incorporate the follow-up questions if needed to add context
    and clarity to the final response. You will write a reply in the user's voice. It will use the same pronouns,
    such as "I" and as many of the user's words as possible. It will be addressed to a third party
    reading the conversation and in the voice and style of the user.
    """

    if user_language != "en":
        target_language = language_name(user_language)
        ending_message += f"""
        Then translate the synthesized response into {target_language}.

        Output format rules (critical):
        - Output plain text only.
        - If you are confident in the translation: output ONLY {target_language} (do not include English).
        - If you are NOT confident in the translation: output ONLY English (do not include a translation).
        - Do NOT include language names or headings (do not write 'English:', or '{target_language}:' anywhere).
        - Do not add parentheses or extra notes (no '(English)' etc.).
    """

    results = chat_completion(
        messages=[
            {"role": "system", "content": system_message},
        ]
        + messages
        + [
            {"role": "system", "content": ending_message},
        ],
        model=model,
        openai_client=openai_client,
        openai_api=openai_api,
        temperature=temperature,
        json_mode=False,
    )
    assert isinstance(results, str)
    return results


def define_fields_from_dict(
    field_dict: Dict[str, Any], fields_to_ignore: Optional[List] = None
) -> None:
    """
    Assign values from a dictionary to corresponding Docassemble interview fields.

    Docassemble and built-in keywords are never defined by this function. If
    fields_to_ignore is provided, those fields will also be ignored.

    Args:
        field_dict (Dict[str, Any]): A dictionary of fields to define, with the key
            being the field name and the value presumably taken from the output of
            extract_fields_from_text.
        fields_to_ignore (Optional[List]): A list of fields to ignore. Defaults to
            None. Should be used to ensure safety when defining fields from untrusted
            sources. E.g., ["user_is_logged_in"]

    Example:
    With `users[0]` already defined, assign reviewed field values to the
    first person in the interview:

    **Input (interview YAML)**

    ```yaml
    code: |
      define_fields_from_dict(
          {"users[0].name.first": "Alex", "users[0].name.last": "Rivera"},
      )
    ```
    """
    if not isinstance(field_dict, dict):
        log("Field dict is not a dictionary.")
        return

    for field in field_dict:
        if field in always_reserved_names or (
            fields_to_ignore and field in fields_to_ignore
        ):
            continue
        define(field, field_dict[field])


def translate_text(
    text: str,
    input_language: str = "",
    output_language: str = "en",
    include_original: bool = False,
    custom_instructions: Optional[str] = "",
    openai_client: Optional[OpenAI] = None,
    openai_api: Optional[str] = None,
    temperature: float = 0,
    model: Optional[str] = None,
) -> str:
    """
    Given some text, translate it into another language.

    Args:
        text (str): The text to translate.
        input_language (str): Optional source language code (ISO 639-1 or ISO 639-3). If blank, the model will infer it.
        output_language (str): Target language code (ISO 639-1 or ISO 639-3). Defaults to "en".
        include_original (bool): If True, includes the original text after the translation. If False, returns only the translated text. Defaults to False.
        custom_instructions (str): Optional extra instructions for translation style/constraints.
        openai_client (Optional[OpenAI]): An OpenAI client object, optional.
        openai_api (Optional[str]): An OpenAI API key, optional. If provided, a new OpenAI client will be created.
        temperature (float): The temperature to use for GPT. Defaults to 0.
        model (str): The model to use for the GPT API. If not provided, uses the configured default model or the first available small model.

    Returns:
        The translated text.

    Example:
    Translate gathered `notice_text` in a code block, then display
    `translated_notice`. The generated wording may vary:

    **Input (interview YAML)**

    ```yaml
    code: |
      translated_notice = translate_text(
          notice_text, input_language="en", output_language="es"
      )
    ```
    """
    if not text or not str(text).strip():
        return ""

    if (
        input_language
        and output_language
        and input_language.strip() == output_language.strip()
    ):
        return text

    system_message = f"""You are a translation assistant.

    Please translate the user_message from {language_name(input_language) if input_language else "unknown language (detect from the text)"} into {language_name(output_language)}.

    Rules:
    - Output ONLY the translated text.
    - Do NOT include headings or labels (no 'English:', 'Spanish:', 'Translation:', etc.).
    - Preserve the original meaning.
    - Preserve basic formatting (line breaks, bullet points) when reasonable.

    {custom_instructions}
    """

    results = chat_completion(
        system_message=system_message,
        user_message=text,
        model=model,
        openai_client=openai_client,
        openai_api=openai_api,
        temperature=temperature,
        json_mode=False,
    )
    assert isinstance(results, str)
    if include_original:
        return str(results + "\n\n" + text).strip()
    return results.strip()


class Goal(DAObject):
    """
    A class to represent a goal.

    Attributes:
        name (str): The name of the goal
        description (str): A description of the goal
        satisfied (bool): Whether the goal is satisfied

    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up.goal_dict["goal_0"].description }
    ```

    Example:
    A goal in a GoalSatisfactionList’s goal_dict.
    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up.goal_dict["goal_0"].description }
    ```
    """

    def response_satisfies_me_or_follow_up(
        self,
        messages: List[Dict[str, str]],
        openai_client: Optional[OpenAI] = None,
        model: Optional[str] = None,
        system_message: Optional[str] = None,
        llm_assumed_role: Optional[str] = "teacher",
        user_assumed_role: Optional[str] = "student",
    ) -> str:
        """
        Returns the text of the next question to ask the user or the string "satisfied"
        if the user's response satisfies the goal.

        Args:
            messages (List[Dict[str, str]]): The messages to check
            openai_client (Optional[OpenAI]): An OpenAI client object. Defaults to None.
            model (str): The model to use for the OpenAI API. If not provided, uses the configured default model or the first available small model.
            system_message (Optional[str]): The system message to use for the OpenAI API. Defaults to None.
            llm_assumed_role (Optional[str]): The role for the LLM to assume. Defaults to "teacher".
            user_assumed_role (Optional[str]): The role for the user to assume. Defaults to "student".

        Returns:
            The text of the next question to ask the user or the string "satisfied"

        Example:
        With a GoalSatisfactionList and `conversation` containing dictionaries
        with `role` and `content`, request a follow-up for one goal:

        **Input (interview YAML)**

        ```yaml
        code: |
          next_question = follow_up.goal_dict["goal_0"].response_satisfies_me_or_follow_up(messages=conversation)
        ```
        """
        if not model:
            model = get_default_model(openai_client=openai_client)

        if not system_message:
            system_message = f"""You are a {llm_assumed_role} who is helping to improve and get relevant and thoughtful information from a {user_assumed_role}.
            You will be ready
            to encourage the {user_assumed_role} to dig deeper if the answer is shallow and lacks detail,
            but if the answer is complete you will not need to ask a follow-up.

            Read the entire exchange with the {user_assumed_role}, in light of this goal:
            ```{ self.description }```

            Respond with the exact text "satisfied" (and no other text) if the goal is satisfied. If the goal is not satisfied,
            respond with a brief follow-up question that directs the {user_assumed_role} toward the goal. If they have already provided a partial
            response, encourage them to provide more information with an appropriate follow-up question. Your follow-up should be short, and
            organized as a narrative sentence.
            """

        results = chat_completion(
            messages=[
                {"role": "system", "content": system_message},
            ]
            + messages,
            openai_client=openai_client,
            model=model,
        )
        assert isinstance(results, str)
        return results

    def get_next_question(
        self,
        thread_so_far: List[Dict[str, str]],
        openai_client: Optional[OpenAI] = None,
        model: Optional[str] = None,
    ) -> str:
        """
        Returns the text of the next question to ask the user.

        Args:
            thread_so_far (List[Dict[str, str]]): The thread of the conversation so far
            openai_client (Optional[OpenAI]): An OpenAI client object. Defaults to None.
            model (str): The model to use for the OpenAI API. If not provided, uses the configured default model or the first available small model.

        Returns:
            The text of the next question to ask the user.

        Example:
        With a GoalSatisfactionList and `conversation` containing dictionaries
        with `role` and `content`, request a follow-up for one goal:

        **Input (interview YAML)**

        ```yaml
        code: |
          next_question = follow_up.goal_dict["goal_0"].get_next_question(thread_so_far=conversation)
        ```
        """
        if not model:
            model = get_default_model(openai_client=openai_client)

        system_instructions = f"""You are helping the user to satisfy this goal with their response: "{ self.description }". Ask a brief appropriate follow-up question that directs the user toward the goal. If they have already provided a partial response, explain why and how they should expand on it."""

        messages = [{"role": "system", "content": system_instructions}]
        results = chat_completion(
            messages=messages + thread_so_far,
            openai_client=openai_client,
            temperature=0.5,
            model=model,
        )
        assert isinstance(results, str)
        return results

    def __str__(self):
        return f'"{ self.name }": "{ self.description }"'


class GoalDict(DADict):
    """
    A class to represent a DADict of Goals.

    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up.goal_dict.satisfied() }
    ```

    Example:
    A dictionary of goals created by a GoalSatisfactionList.
    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up.goal_dict.satisfied() }
    ```
    """

    def init(self, *pargs, **kwargs):
        super().init(*pargs, **kwargs)
        self.object_type = Goal
        self.auto_gather = False

    def satisfied(self) -> bool:
        """
        Returns True if all goals are satisfied, False otherwise.

        Returns:
            True if all goals are satisfied, False otherwise.

        With a configured GoalSatisfactionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          all_goals_satisfied = follow_up.goal_dict.satisfied()
        ```

        Example:
        With a configured GoalSatisfactionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          all_goals_satisfied = follow_up.goal_dict.satisfied()
        ```
        """
        return all(
            [
                goal.satisfied if hasattr(goal, "satisfied") else False
                for goal in self.values()
            ]
        )


class GoalQuestion(DAObject):
    """
    A class to represent a question about a goal.

    Attributes:
        goal (Goal): The goal the question is about
        question (str): The question to ask the user
        response (str): The user's response to the question

    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up[0].response }
    ```

    Example:
    An entry created by a GoalSatisfactionList.
    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up[0].response }
    ```
    """

    @property
    def complete(self):
        """
        Returns True if the goal, question, and response attributes are present.

        Example:
        Docassemble uses this property during list gathering. Accessing it
        triggers any missing question and response attributes:

        **Input (interview YAML)**

        ```yaml
        code: |
          first_response_complete = follow_up[0].complete
        ```
        """
        self.goal
        self.question
        self.response
        return True


class GoalSatisfactionList(DAList):
    """
    A class to help ask the user questions until all goals are satisfied.

    Uses an LLM to prompt the user with follow-up questions if the initial response isn't complete.
    By default, the number of follow-up questions is limited to 10.

    This can consume a lot of tokens, as each follow-up has a chance to send the whole conversation
    thread to the LLM.

    By default, this will use the OpenAI API key defined in the global configuration under this path:

    ```
    open ai:
        key: sk-...
    ```

    You can specify the path to an alternative configuration by setting the `openai_configuration_path` attribute.

    This object does NOT accept the key as a direct parameter, as that will be leaked in the user's answers.

    Attributes:
        goals (List[Goal]): The goals in the list, provided as a dictionary
        goal_list (GoalList): The list of Goals
        question_limit (int): The maximum number of follow-up questions to ask the user
        question_per_goal_limit (int): The maximum number of follow-up questions to ask the user per goal
        initial_draft (str): The initial draft of the user's response
        initial_question (str): The original question posed in the interview

    With an LLM provider configured on the server:

    **Input (interview YAML)**

    ```yaml
    include:
      - docassemble.ALToolbox:goal_satisfy.yml
    ---
    objects:
      - follow_up: GoalSatisfactionList.using(goals=["Describe what happened", "Explain when it happened"], initial_question="Describe the incident")
    ---
    question: |
      Describe the incident
    fields:
      - Description: follow_up.initial_draft
        datatype: area
    ---
    code: |
      follow_up.gather()
      draft_summary = follow_up.synthesize_draft_response()
    ```

    Example:
    With an LLM provider configured on the server:

    **Input (interview YAML)**

    ```yaml
    include:
      - docassemble.ALToolbox:goal_satisfy.yml
    ---
    objects:
      - follow_up: GoalSatisfactionList.using(goals=["Describe what happened", "Explain when it happened"], initial_question="Describe the incident")
    ---
    question: |
      Describe the incident
    fields:
      - Description: follow_up.initial_draft
        datatype: area
    ---
    code: |
      follow_up.gather()
      draft_summary = follow_up.synthesize_draft_response()
    ```
    """

    def init(self, *pargs, **kwargs):
        super().init(*pargs, **kwargs)
        self.object_type = GoalQuestion
        self.complete_attribute = "complete"

        if not hasattr(self, "question_limit"):
            self.question_limit = 10

        if not hasattr(self, "goal_dict"):
            self.initializeAttribute("goal_dict", GoalDict)

        if hasattr(self, "goals"):
            if isinstance(self.goals, dict):
                for goal in self.goals:
                    self.goal_dict.initializeObject(
                        goal["name"],
                        Goal.using(
                            name=goal["name"],
                            description=goal["description"],
                            satisfied=False,
                        ),
                    )
            elif isinstance(self.goals, list):
                for idx, goal in enumerate(self.goals):
                    self.goal_dict.initializeObject(
                        f"goal_{idx}",
                        Goal.using(
                            name=f"goal_{idx}", description=goal, satisfied=False
                        ),
                    )
            del self.goals
            self.goal_dict.gathered = True

        if not hasattr(self, "model"):
            self.model = get_default_model()

        if not hasattr(self, "question_per_goal_limit"):
            self.question_per_goal_limit = 3

    # def count_attempts(self, goal: Goal) -> int:
    #    """Returns the number of times the user has attempted to satisfy the given goal."""
    #    log("Counting attempts")
    #    return len([e for e in self.elements if e.goal == goal])

    def mark_satisfied_goals(self) -> None:
        """
        Marks goals as satisfied if the user's response satisfies the goal.
        This should be used as soon as the user gives their initial reply.

        Example:
        After gathering `follow_up.initial_draft`, check the initial response
        before starting the follow-up questions:

        **Input (interview YAML)**

        ```yaml
        code: |
          follow_up.mark_satisfied_goals()
        ```
        """
        extracted_fields = match_goals_from_text(
            self.initial_question,
            self.initial_draft,
            self.goal_dict,
            model=self.model,
        )
        for field in extracted_fields:
            if field in self.goal_dict and extracted_fields[field]:
                self.goal_dict[field].satisfied = True

    def keep_going(self) -> bool:
        """
        Returns True if there is at least one unsatisfied goal and if the number of follow-up questions asked is less than the question limit, False otherwise.

        Returns:
            True if there is at least one unsatisfied goal and if the number of follow-up questions asked is less than the question limit, False otherwise.

        Example:
        With `follow_up` configured as a `GoalSatisfactionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          can_ask_another_question = follow_up.keep_going()
        ```
        """
        if not self._get_next_unsatisfied_goal() or self.satisfied():
            return False
        return len(self.elements) < self.question_limit

    def need_more_questions(self) -> bool:
        """
        Returns True if there is at least one unsatisfied goal, False otherwise.

        Also has the side effect of checking the user's most recent response to see if it satisfies the goal
        and updating the next question to be asked.

        Returns:
            True if there is at least one unsatisfied goal, False otherwise.

        Example:
        With `follow_up` configured as a `GoalSatisfactionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          follow_up.there_is_another = follow_up.need_more_questions()
        ```
        """
        goal = self._get_next_unsatisfied_goal()
        if not goal:
            return False

        status = goal.response_satisfies_me_or_follow_up(
            messages=self._get_related_thread(goal),
            model=self.model,
        )

        # log(
        #     f"Checking if {goal} was satisfied by thread { self._get_related_thread(goal) }. Status is { status }"
        # )
        if status.strip().lower() == "satisfied":
            goal.satisfied = True
            # log(f"Goal { goal } was satisfied by the user's follow-up response")
            return self.need_more_questions()
        else:
            # log(f"Goal { goal } was not satisfied by the user's follow-up response")
            # log(f"Setting the next question to { status }.")
            self.next_question = status

        return self.keep_going()

    def satisfied(self) -> bool:
        """
        Returns True if all goals are satisfied, False otherwise.

        Returns:
            True if all goals are satisfied, False otherwise.

        Example:
        With `follow_up` configured as a `GoalSatisfactionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          response_is_complete = follow_up.satisfied()
        ```
        """
        return self.goal_dict.satisfied()

    def _get_next_unsatisfied_goal(self) -> Optional[Goal]:
        """Returns the next unsatisfied goal."""
        next_goal = next((g for g in self.goal_dict.values() if not g.satisfied), None)
        # log(f"Next unsatisfied candidate goal is { next_goal }")

        # if next_goal and (self.count_attempts(next_goal) >= self.question_per_goal_limit):
        #    # Move on after 3 tries
        #    log(f"Moving on from { next_goal } after { self.question_per_goal_limit } tries")
        #    next_goal.satisfied = True
        #    new_goal = self._get_next_unsatisfied_goal()
        #    if new_goal:
        #        # update the question to reflect the new goal
        #        self.next_question = new_goal.get_next_question(self._get_related_thread(new_goal), model=self.model)
        #    return new_goal
        #
        # log(f"Next goal is { next_goal }")
        return next_goal

    def get_next_goal_and_question(self) -> tuple:
        """
        Returns the next unsatisfied goal, along with a follow-up question to ask the user, if relevant.

        Returns:
            A tuple of (Goal, str) where the first item is the next unsatisfied goal and the second item is the next question to ask the user, if relevant.
            If the user's response to the last question satisfied the goal, returns (None, None).

        Example:
        With `follow_up` configured as a GoalSatisfactionList, assign the
        next gathered list entry’s goal and question:

        **Input (interview YAML)**

        ```yaml
        code: |
          follow_up[i].goal, follow_up[i].question = follow_up.get_next_goal_and_question()
        ```
        """
        goal = self._get_next_unsatisfied_goal()

        if not goal:
            # log("No more unsatisfied goals")
            return None, None
        else:
            # This should have been set by the last call to there_is_another
            # unless we're just starting out with the first question
            if not (hasattr(self, "next_question") and self.next_question):
                # log("No question was set by call to there_is_another, getting one now")
                self.next_question = goal.get_next_question(
                    self._get_related_thread(goal),
                    model=self.model,
                )
            else:
                log(
                    f"Using next question { self.next_question } which was previously set"
                )
            temp_question = self.next_question
            del self.next_question
            return goal, temp_question

    def _get_related_thread(self, goal: Goal) -> List[Dict[str, str]]:
        """Returns a list of messages (with corresponding role) related to the given goal.

        This is appropriate to pass to the OpenAI ChatCompletion APIs.

        Args:
            goal (Goal): The goal to get the related thread for

        Returns:
            A list of messages (with corresponding role) related to the given goal.
        """
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_draft},
        ]
        for element in self.elements:
            # TODO: see how this performs. It could save some tokens to skip the ones that aren't related to the current goal.
            # if element.goal != goal:
            #    continue
            messages.append({"role": "assistant", "content": element.question})
            messages.append({"role": "user", "content": element.response})

        return messages

    def synthesize_draft_response(self) -> str:
        """
        Returns a draft response that synthesizes the user's responses to the questions.

        Returns:
            A draft response that synthesizes the user's responses to the questions.

        Example:
        With `follow_up` configured as a `GoalSatisfactionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          draft_summary = follow_up.synthesize_draft_response()
        ```
        """
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_draft},
        ]
        for question in self.elements:
            messages.append({"role": "assistant", "content": question.question})
            messages.append({"role": "user", "content": question.response})
        return synthesize_user_responses(
            custom_instructions="",
            messages=messages,
            model=self.model,
        )

    def provide_feedback(
        self, feedback_prompt: str = ""
    ) -> Union[List[Any], Dict[str, Any], str]:
        """
        Returns feedback to the user based on the goals they satisfied.

        Args:
            feedback_prompt (str): The prompt to use for the feedback. Defaults to "".

        Returns:
            Feedback to the user based on the goals they satisfied.

        Example:
        With `follow_up` configured as a `GoalSatisfactionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          draft_feedback = follow_up.provide_feedback(feedback_prompt="Explain which details are still missing.")
        ```
        """
        if not feedback_prompt:
            feedback_prompt = """
            You are a helpful instructor who is providing feedback to a student
            based on their reflection and response to any questions you asked.

            Review the student's response and provide helpful and growth-encouraging
            feedback on how well they addressed the goals you set out for them.
            If they met the goals but could dig deeper, offer specific feedback on
            how they could do so in their next reflection, which may have a different topic.
            Keep your feedback short and actionable without getting wordy or overly verbose.
            """
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_draft},
        ]
        for question in self.elements:
            messages.append({"role": "assistant", "content": question.question})
            messages.append({"role": "user", "content": question.response})

        messages.append({"role": "assistant", "content": feedback_prompt})

        return chat_completion(
            messages=messages,
            model=self.model,
        )


class GoalOrientedQuestion(DAObject):
    """
    A class to represent a question in a goal-oriented questionnaire.

    Attributes:
        question (str or dict): The question to ask the user (text or field structure)
        response (str or dict): The user's response to the question (text or field values)

    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up[0].response }
    ```

    Example:
    An entry created by a GoalOrientedQuestionList.
    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ follow_up[0].response }
    ```
    """

    @property
    def complete(self):
        """
        Returns True if the question and response attributes are present.

        Example:
        Docassemble uses this property during list gathering. Accessing it
        triggers any missing question and response attributes:

        **Input (interview YAML)**

        ```yaml
        code: |
          first_response_complete = follow_up[0].complete
        ```
        """
        self.question
        self.response
        return True

    def response_as_text(self) -> str:
        """
        Returns the response in a readable text format for the LLM.

        Combines both structured responses from response_dict and the open-ended response.
        Uses original labels from the question for better context.
        Handles checkboxes specially by using .true_values() to show only checked items.

        Returns:
            A formatted string representation of all responses.

        After gathering the first entry in a GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          response_text = follow_up[0].response_as_text()
        ```

        Example:
        After gathering the first entry in a GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          response_text = follow_up[0].response_as_text()
        ```
        """
        response_parts = []

        # Add structured field responses if they exist
        if hasattr(self, "response_dict") and len(self.response_dict) > 0:
            # Build a mapping from underscored keys to original labels and datatypes
            label_mapping = {}
            datatype_mapping = {}
            if isinstance(self.question, dict):
                for field_spec in self.question.get("fields", []):
                    underscored_key = space_to_underscore(field_spec["label"])
                    label_mapping[underscored_key] = field_spec["label"]
                    datatype_mapping[underscored_key] = field_spec.get(
                        "datatype", "text"
                    )

            # Use original labels when displaying responses
            for key, value in self.response_dict.items():
                # Use the original label if available, otherwise use the key
                label = label_mapping.get(key, key)
                datatype = datatype_mapping.get(key, "text")

                # Handle checkboxes specially - only show checked values
                if datatype == "checkboxes":
                    if hasattr(value, "true_values"):
                        checked_values = value.true_values()
                        if checked_values:
                            response_parts.append(
                                f"{label}: {', '.join(str(v) for v in checked_values)}"
                            )
                    elif value:  # Fallback if not a proper DADict
                        response_parts.append(f"{label}: {value}")
                elif value:  # Only include non-empty responses for other field types
                    response_parts.append(f"{label}: {value}")

        # Add the open-ended response
        if hasattr(self, "response") and self.response:
            if response_parts:
                # If we already have structured responses, add a separator
                response_parts.append(f"Additional comments: {self.response}")
            else:
                # If only open-ended response exists
                response_parts.append(str(self.response))

        return "\n".join(response_parts) if response_parts else ""

    def build_field_list(self) -> List[Dict[str, Any]]:
        """
        Build a field list from this question object for use in docassemble fields.

        Returns:
            A list of field dictionaries suitable for use in a fields: code: block

        Example:
        With a GoalOrientedQuestionList whose next entry’s `question` has
        already been generated:

        **Input (interview YAML)**

        ```yaml
        question: |
          Please tell us more
        fields:
          - code: follow_up[i].build_field_list()
        ```
        """
        field_list = []

        if isinstance(self.question, dict):
            # Add structured fields from the LLM, storing them in response_dict
            for field_spec in self.question.get("fields", []):
                # Use attr_name() to build the proper field path
                field_dict = {
                    "label": field_spec["label"],
                    "field": self.attr_name(
                        f"response_dict['{space_to_underscore(field_spec['label'])}']"
                    ),
                }
                if "datatype" in field_spec:
                    field_dict["datatype"] = field_spec["datatype"]
                if "choices" in field_spec and field_spec.get("datatype") in [
                    "radio",
                    "checkboxes",
                ]:
                    field_dict["choices"] = field_spec["choices"]
                if "required" in field_spec:
                    field_dict["required"] = field_spec["required"]
                field_list.append(field_dict)

        return field_list


class GoalOrientedQuestionList(DAList):
    """
    A class to help ask the user follow-up questions until their response satisfies a single rubric.

    Unlike GoalSatisfactionList which tracks multiple individual goals, this class focuses on a single
    rubric that describes what constitutes a complete response. The AI will continue asking follow-up
    questions until the response satisfies the rubric or the question limit is reached.

    This can consume a lot of tokens, as each follow-up has a chance to send the whole conversation
    thread to the LLM.

    By default, this will use the OpenAI API key defined in the global configuration under this path:

    ```
    open ai:
        key: sk-...
    ```

    You can specify the path to an alternative configuration by setting the `openai_configuration_path` attribute.

    This object does NOT accept the key as a direct parameter, as that will be leaked in the user's answers.

    Attributes:
        rubric (str): The rubric that describes what constitutes a complete response
        question_limit (int): The maximum number of follow-up questions to ask the user. Defaults to 6.
        initial_draft (str, optional): The initial draft of the user's response (for open-ended initial questions)
        initial_draft_dict (DADict, optional): Dictionary of structured responses (for structured initial questions)
        initial_draft_response (str, optional): Open-ended response for structured initial questions
        initial_question (str): The original question posed in the interview
        use_structured_initial_question (bool): If True, generate structured fields for initial question. Defaults to False.
        model (str): The model to use for the OpenAI API. Defaults to "gpt-6-luna".
        llm_assumed_role (str): The role for the LLM to assume. Defaults to "legal aid intake worker".
        user_assumed_role (str): The role for the user to assume. Defaults to "applicant for legal help".
        user_language (str): The language of the user that the questions should be written in, in addition to English. Uses ISO 639-1 two-letter codes or ISO 639-3 three-letter codes. Defaults to "en".
        skip_moderation (bool): If True, skips moderation checks when generating structured fields. Defaults to True.
        reasoning_effort (Optional[Literal["minimal", "low", "medium", "high"]]): The level of reasoning effort to use when generating responses. Defaults to "low"; use "minimal" for increased speed.

    With an LLM provider configured on the server:

    **Input (interview YAML)**

    ```yaml
    include:
      - docassemble.ALToolbox:goal_oriented_question.yml
    ---
    objects:
      - follow_up: GoalOrientedQuestionList.using(rubric="The response explains what happened and when.", initial_question="Describe the incident")
    ---
    question: |
      Describe the incident
    fields:
      - Description: follow_up.initial_draft
        datatype: area
    ---
    code: |
      follow_up.gather()
      draft_summary = follow_up.synthesize_draft_response()
    ```

    Example:
    With an LLM provider configured on the server:

    **Input (interview YAML)**

    ```yaml
    include:
      - docassemble.ALToolbox:goal_oriented_question.yml
    ---
    objects:
      - follow_up: GoalOrientedQuestionList.using(rubric="The response explains what happened and when.", initial_question="Describe the incident")
    ---
    question: |
      Describe the incident
    fields:
      - Description: follow_up.initial_draft
        datatype: area
    ---
    code: |
      follow_up.gather()
      draft_summary = follow_up.synthesize_draft_response()
    ```
    """

    reasoning_effort: Optional[Literal["minimal", "low", "medium", "high"]]

    def init(self, *pargs, **kwargs):
        super().init(*pargs, **kwargs)
        self.object_type = GoalOrientedQuestion
        self.complete_attribute = "complete"

        if not hasattr(self, "question_limit"):
            self.question_limit = 6

        if not hasattr(self, "model"):
            self.model = get_default_model()

        if not hasattr(self, "llm_assumed_role"):
            self.llm_assumed_role = "legal aid intake worker"

        if not hasattr(self, "user_assumed_role"):
            self.user_assumed_role = "applicant for legal help"

        if not hasattr(self, "user_language"):
            self.user_language = "en"

        if not hasattr(self, "use_structured_initial_question"):
            self.use_structured_initial_question = False

        if not hasattr(self, "skip_moderation"):
            self.skip_moderation = True

        if not hasattr(self, "reasoning_effort"):
            self.reasoning_effort = "low"

    def bilingual_rule(self) -> str:
        """
        Return prompt instructions for the question list’s configured language.

        Example:
        With `follow_up.user_language` set, get the language instructions for
        a custom prompt used with this GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          language_instructions = follow_up.bilingual_rule()
        ```
        """
        if self.user_language == "en":
            return (
                "- Write questions, field labels, and choice text in English.".rstrip()
            )

        target_language = language_name(self.user_language)
        return f"""
            - For EVERY user-visible string (question_text, each field label, and each choice string), write it bilingually as: <English text> / <{target_language} translation>.
            - Use EXACTLY this separator format with spaces: 'English text / Translated text'. English must come first.
            - Do NOT include language names (do not write 'English / {target_language}:' or similar).
            - Do not add parentheses or extra notes (no '(English)' etc.).
            - If you are unsure of the translation, repeat the English text after the slash.
            - Example: 'What is your name? / ¿Cómo te llamas?'
            """.rstrip()

    def generate_initial_question_fields(self) -> Dict[str, Any]:
        """
        Generate structured fields for the initial question using the LLM.

        This allows the initial question to use structured fields (radio, checkboxes, etc.)
        instead of requiring an open-ended narrative response.

        Returns:
            A dict with the structure for the initial question fields.

        Example:
        With `follow_up` configured as a GoalOrientedQuestionList and
        `use_structured_initial_question=True`, generate the initial question:

        **Input (interview YAML)**

        ```yaml
        code: |
          follow_up.initial_question_structure = follow_up.generate_initial_question_fields()
        ```
        """
        system_message = f"""You are a {self.llm_assumed_role} creating an intake form.

        Based on this question, generate between 1 and 3 structured fields to gather the initial information:

        Question: {self.initial_question}

        Goal: {self.rubric}

        Create structured fields that will help gather relevant information.

        Whenever possible, use structured field types (yes/no, multiple choice, checkboxes, date, currency, etc.).
        Only use open-ended text/area fields when a limited response format is insufficient.

        Respond with a JSON object in this format:
        {{
          "question_text": "Brief intro text for the question screen",
          "fields": [
            {{
              "label": "Field label text",
              "field": "temp_field_1",
              "datatype": "yesnoradio|radio|checkboxes|text|area|date|currency|email",
              "choices": ["Option 1", "Option 2"],  // only for radio/checkboxes
              "required": false
            }}
          ]
        }}

        Guidelines:
        - Generate 1-3 specific fields that help gather information relevant to the rubric
        - Use yesnoradio for yes/no questions
        - Use radio for single-choice questions (2-5 options)
        - Use checkboxes for multiple-choice questions
        - Use text for short text responses
        - Use area when longer narrative is needed
        - Use date only when a precise date is likely to be known, or text when the date is likely to be approximate
        - Use currency for dollar amounts
        - Use email for email addresses
        - All fields must have required: false
        {self.bilingual_rule()}
        - Write questions and field labels at about a 6th-grade reading level
        - Ask one question per field, avoiding compound questions
        """

        results = chat_completion(
            messages=[
                {"role": "system", "content": system_message},
            ],
            model=self.model,
            json_mode=True,
            skip_moderation=self.skip_moderation,
            reasoning_effort=self.reasoning_effort,
        )
        assert isinstance(results, dict)
        return results

    def build_initial_field_list(self) -> List[Dict[str, Any]]:
        """
        Build field list for the initial question when using structured format.

        Returns:
            A list of field dictionaries suitable for use in a fields: code: block

        GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        question: |
          Tell us about the incident
        fields:
          - code: follow_up.build_initial_field_list()
        ```

        Example:
        After generating `follow_up.initial_question_structure` for a
        GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        question: |
          Tell us about the incident
        fields:
          - code: follow_up.build_initial_field_list()
        ```
        """
        if not hasattr(self, "initial_question_structure"):
            self.initial_question_structure = self.generate_initial_question_fields()

        field_list = []
        for field_spec in self.initial_question_structure.get("fields", []):
            field_dict = {
                "label": field_spec["label"],
                "field": self.attr_name(
                    f"initial_draft_dict['{space_to_underscore(field_spec['label'])}']"
                ),
            }
            if "datatype" in field_spec:
                field_dict["datatype"] = field_spec["datatype"]
            if "choices" in field_spec and field_spec.get("datatype") in [
                "radio",
                "checkboxes",
            ]:
                field_dict["choices"] = field_spec["choices"]
            if "required" in field_spec:
                field_dict["required"] = field_spec["required"]
            field_list.append(field_dict)

        return field_list

    def initial_response_as_text(self) -> str:
        """
        Returns the initial response in text format, handling both string and dict formats.

        Handles checkboxes specially by using .true_values() to show only checked items.

        Returns:
            A formatted string representation of the initial response.

        After gathering the initial response in a GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          initial_response_text = follow_up.initial_response_as_text()
        ```

        Example:
        After gathering the initial response in a GoalOrientedQuestionList:

        **Input (interview YAML)**

        ```yaml
        code: |
          initial_response_text = follow_up.initial_response_as_text()
        ```
        """
        # If initial_draft is a string (traditional open-ended response)
        if hasattr(self, "initial_draft") and isinstance(self.initial_draft, str):
            return self.initial_draft

        # If using structured initial question with initial_draft_dict
        if hasattr(self, "initial_draft_dict") and len(self.initial_draft_dict) > 0:
            response_parts = []

            # Build mapping from underscored keys to original labels and datatypes
            label_mapping = {}
            datatype_mapping = {}
            if hasattr(self, "initial_question_structure"):
                for field_spec in self.initial_question_structure.get("fields", []):
                    underscored_key = space_to_underscore(field_spec["label"])
                    label_mapping[underscored_key] = field_spec["label"]
                    datatype_mapping[underscored_key] = field_spec.get(
                        "datatype", "text"
                    )

            # Use original labels when displaying responses
            for key, value in self.initial_draft_dict.items():
                label = label_mapping.get(key, key)
                datatype = datatype_mapping.get(key, "text")

                # Handle checkboxes specially - only show checked values
                if datatype == "checkboxes":
                    if hasattr(value, "true_values"):
                        checked_values = value.true_values()
                        if checked_values:
                            response_parts.append(
                                f"{label}: {', '.join(str(v) for v in checked_values)}"
                            )
                    elif value:  # Fallback if not a proper DADict
                        response_parts.append(f"{label}: {value}")
                elif value:  # Only include non-empty responses for other field types
                    response_parts.append(f"{label}: {value}")

            # Add open-ended response if provided
            if hasattr(self, "initial_draft_response") and self.initial_draft_response:
                if response_parts:
                    response_parts.append(
                        f"Additional comments: {self.initial_draft_response}"
                    )
                else:
                    response_parts.append(str(self.initial_draft_response))

            return "\n".join(response_parts) if response_parts else ""

        # Fallback to empty string if nothing is set
        return ""

    def keep_going(self) -> bool:
        """
        Returns True if the response is not yet complete and the question limit hasn't been reached.

        Returns:
            True if more questions can be asked, False otherwise.

        Example:
        With `follow_up` configured as a `GoalOrientedQuestionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          can_ask_another_question = follow_up.keep_going()
        ```
        """
        if self.satisfied():
            return False
        return len(self.elements) < self.question_limit

    def need_more_questions(self) -> bool:
        """
        Returns True if the user needs to answer more questions, False otherwise.

        Also has the side effect of checking the user's most recent response to see if it satisfies
        the rubric and updating the next question to be asked.

        Returns:
            True if more questions are needed, False otherwise.

        Example:
        With `follow_up` configured as a `GoalOrientedQuestionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          follow_up.there_is_another = follow_up.need_more_questions()
        ```
        """
        status = self._check_satisfaction()

        if status == "satisfied":
            self.next_question = None
            return False
        else:
            self.next_question = status

        return self.keep_going()

    def satisfied(self) -> bool:
        """
        Returns True if the rubric is satisfied, False otherwise.

        Returns:
            True if the rubric is satisfied, False otherwise.

        Example:
        With `follow_up` configured as a `GoalOrientedQuestionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          response_is_complete = follow_up.satisfied()
        ```
        """
        if not hasattr(self, "_satisfied"):
            self._satisfied = False
        return self._satisfied

    def _check_satisfaction(self) -> Union[str, Dict[str, Any]]:
        """Checks if the user's responses satisfy the rubric.

        Returns:
            Either the string "satisfied" if the rubric is satisfied, or a dict with generated fields for the next question.
        """
        system_message = f"""You are a {self.llm_assumed_role} who is helping to get relevant and thoughtful information from a {self.user_assumed_role}.
        You will be ready to encourage the {self.user_assumed_role} to provide more information if it is helpful at this stage,
        but if the answer is complete you will not need to ask a follow-up.

        Read the entire exchange with the {self.user_assumed_role}, in light of this goal:
        ```{self.rubric}```

        If the goal or rubric is satisfied, respond with a JSON object containing only:
        {{"status": "satisfied"}}

        If the goal or rubric is NOT satisfied, generate a follow-up question with no more than 3 specific fields to gather missing information.
        The user will always have an opportunity to provide additional open-ended context in a text area field that you do not need to
        generate.

        Your goal is to gently encourage a complete response, but be humble as you are only a simple
        AI tool and the user may not be comfortable sharing certain information.

        CRITICAL: Before generating any follow-up question, carefully review ALL previous responses in the conversation thread.
        - DO NOT ask for information that has already been provided anywhere in the thread, even if the format was different than expected
        - Do NOT re-ask the same thing with slightly different wording.
        - If the user says "I already answered" or similar, ACCEPT their previous answer and mark that topic as satisfied
        - If the user provides information that partially answers a question, DO NOT ask for the exact same information again
        - Only ask clarifying questions if critical details are genuinely missing AND the user hasn't already declined to provide them
        - Only ask a clarification about an already-mentioned topic if you can name a specific missing detail (who/what/when/where/which document/which deadline) and your prompt is materially different.
            - In that case, label it as a clarification (e.g., "Clarify: ...") and keep it narrowly scoped.
        - If a question has been asked 2+ times without a satisfactory answer, STOP asking and move to different missing information

        Respond with a JSON object in this format:
        {{
          "status": "continue",
          "question_text": "Brief intro text for the question screen",
          "fields": [
            {{
              "label": "Field label text",
              "field": "temp_field_1",
              "datatype": "yesnoradio|radio|checkboxes|text|area|date|currency|email",
              "choices": ["Option 1", "Option 2"],  // only for radio/checkboxes
              "required": false
            }}
          ]
        }}

        Guidelines:
        - Generate 1-3 specific fields that help gather information relevant to the rubric
        - Use yesnoradio for yes/no questions
        - Use radio for single-choice questions (2-5 options)
        - Use checkboxes for multiple-choice questions
        - Use text for short text responses
        - Use area when longer narrative is needed
        - Use date only when a precise date is likely to be known, or text when the date is likely to be approximate
        - Use currency for dollar amounts
        - Use email for email addresses
        - All fields must have required: false
        {self.bilingual_rule()}
        - Write questions and field labels at about a 6th-grade reading level

        Use structured question types (yesnoradio, radio, checkboxes, date, currency, email)
        as much as possible and whenever presenting multiple options. Only use an open-ended question when absolutely necessary.
        You can direct the user to provide additional context in the open-ended text area that will always be present if an "other"
        option is likely to be needed.
        """

        # Build message thread
        messages = [{"role": "system", "content": system_message}]

        # Add a summary of collected information as a user message for better caching
        if len(self.elements) > 0:
            collected_info = []
            for element in self.elements:
                element_summary = element.response_as_text()
                if element_summary:
                    collected_info.append(element_summary)

            if collected_info:
                summary_message = f"""INFORMATION ALREADY COLLECTED:
                {chr(10).join(['- ' + info.replace(chr(10), ' ') for info in collected_info])}

                IMPORTANT: Do not ask for any information listed above unless it is genuinely incomplete or unclear."""
                messages.append({"role": "user", "content": summary_message})

        # Add the conversation thread
        messages.extend(self._get_thread())

        results = chat_completion(
            messages=messages,
            model=self.model,
            json_mode=True,
            skip_moderation=self.skip_moderation,
            reasoning_effort=self.reasoning_effort,
        )
        assert isinstance(results, dict)

        if (
            results.get("status") == "satisfied"
            or isinstance(results, str)
            and results.strip().lower() == "satisfied"
        ):
            self._satisfied = True
            return "satisfied"

        return results

    def get_next_question(self) -> Optional[Union[str, Dict[str, Any]]]:
        """
        Returns the text or field structure of the next question to ask the user.

        Returns:
            The text/fields of the next question, or None if no more questions are needed.

        Example:
        With `follow_up` configured as a GoalOrientedQuestionList, assign the
        next gathered list entry’s question:

        **Input (interview YAML)**

        ```yaml
        code: |
          follow_up[i].question = follow_up.get_next_question()
        ```
        """
        if not self.keep_going():
            return None

        # This should have been set by the last call to need_more_questions
        # unless we're just starting out
        if hasattr(self, "next_question") and self.next_question is not None:
            temp_question = self.next_question
            del self.next_question
            return temp_question

        # This shouldn't happen if the flow is correct, but handle it gracefully
        return self._check_satisfaction()

    def _get_thread(self) -> List[Dict[str, str]]:
        """Returns a list of messages (with corresponding role) for the conversation thread.

        This is appropriate to pass to the OpenAI ChatCompletion APIs.

        Returns:
            A list of messages (with corresponding role) for the conversation.
        """
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_response_as_text()},
        ]
        for element in self.elements:
            # Serialize question (could be text or dict)
            if isinstance(element.question, dict):
                question_text = element.question.get(
                    "question_text", "Follow-up question"
                )
            else:
                question_text = str(element.question)

            messages.append({"role": "assistant", "content": question_text})
            messages.append({"role": "user", "content": element.response_as_text()})

        return messages

    def synthesize_draft_response(self) -> str:
        """
        Returns a draft response that synthesizes the user's responses to the questions.

        Returns:
            A draft response that synthesizes the user's responses to the questions.

        Example:
        With `follow_up` configured as a `GoalOrientedQuestionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          draft_summary = follow_up.synthesize_draft_response()
        ```
        """
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_response_as_text()},
        ]
        for question in self.elements:
            # Serialize question (could be text or dict)
            if isinstance(question.question, dict):
                question_text = question.question.get(
                    "question_text", "Follow-up question"
                )
            else:
                question_text = str(question.question)

            messages.append({"role": "assistant", "content": question_text})
            messages.append({"role": "user", "content": question.response_as_text()})
        return synthesize_user_responses(
            custom_instructions="",
            messages=messages,
            model=self.model,
            user_language=self.user_language,
        )

    def provide_feedback(
        self, feedback_prompt: str = ""
    ) -> Union[List[Any], Dict[str, Any], str]:
        """
        Returns feedback to the user based on how well they satisfied the rubric.

        Args:
            feedback_prompt (str): The prompt to use for the feedback. Defaults to "".

        Returns:
            Feedback to the user based on how well they satisfied the rubric.

        Example:
        With `follow_up` configured as a `GoalOrientedQuestionList` (see the class
        example), use in the interview’s follow-up flow:

        **Input (interview YAML)**

        ```yaml
        code: |
          draft_feedback = follow_up.provide_feedback(feedback_prompt="Explain which details are still missing.")
        ```
        """
        if not feedback_prompt:
            feedback_prompt = f"""
            You are a helpful instructor who is providing feedback to a student
            based on their reflection and response to any questions you asked.

            Review the student's response in light of this rubric:
            ```{self.rubric}```

            Provide helpful and growth-encouraging feedback on how well they addressed the rubric.
            If they met the rubric but could dig deeper, offer specific feedback on
            how they could do so in their next reflection, which may have a different topic.
            Keep your feedback short and actionable without getting wordy or overly verbose.
            """
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_draft},
        ]
        for question in self.elements:
            # Serialize question (could be text or dict)
            if isinstance(question.question, dict):
                question_text = question.question.get(
                    "question_text", "Follow-up question"
                )
            else:
                question_text = str(question.question)

            messages.append({"role": "assistant", "content": question_text})
            messages.append({"role": "user", "content": question.response_as_text()})

        messages.append({"role": "assistant", "content": feedback_prompt})

        return chat_completion(
            messages=messages,
            model=self.model,
            skip_moderation=self.skip_moderation,
            reasoning_effort=self.reasoning_effort,
        )


class IntakeQuestion(DAObject):
    """
    A class to represent a question in an LLM-assisted intake questionnaire.

    Attributes:
        question (str): The question to ask the user
        response (str): The user's response to the question

    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ intake_screener[0].response }
    ```

    Example:
    An entry created by an IntakeQuestionList.
    After gathering this value:

    **Input (Mako)**

    ```mako
    ${ intake_screener[0].response }
    ```
    """

    @property
    def complete(self):
        """
        Returns True if the question and response attributes are present.

        Example:
        Docassemble uses this property during list gathering. Accessing it
        triggers any missing question and response attributes:

        **Input (interview YAML)**

        ```yaml
        code: |
          first_response_complete = intake_screener[0].complete
        ```
        """
        self.question
        self.response
        return True


class IntakeQuestionList(DAList):
    """
    Class to help create an LLM-assisted intake questionnaire.

    The LLM will be provided a free-form set of in/out criteria (like that
    provided to a phone intake worker), an initial draft question from the user,
    and then guide the user through a series of follow-up questions to gather only
    enough information to determine if the user meets the criteria.

    In/out criteria are often pretty short, so we do not make or support
    embeddings at the moment.

    Attributes:
        criteria (Dict[str, str]): A dictionary of criteria to match, indexed by problem type
        problem_type_descriptions (Dict[str, str]): A dictionary of descriptions of the problem types
        problem_type (str): The type of problem to match. E.g., a unit/department inside the law firm
        initial_problem_description (str): The initial description of the problem from the user
        initial_question (str): The original question posed in the interview
        question_limit (int): The maximum number of follow-up questions to ask the user. Defaults to 10.
        model (str): The model to use for the GPT API. Defaults to gpt-4.1.
        max_output_tokens (int): The maximum number of tokens to return from the API. Defaults to 4096
        llm_role (str): The role the LLM should play. Allows you to customize the script the LLM uses to guide the user.
            We have provided a default script that should work for most intake questionnaires.
        llm_user_qualifies_prompt (str): The prompt to use to determine if the user qualifies. We have provided a default prompt.
        out_of_questions (bool): Whether the user has run out of questions to answer
        qualifies (bool): Whether the user qualifies based on the criteria

    Example:
    With an LLM provider configured, replace the sample screening criteria
    with the criteria used by your organization:

    **Input (interview YAML)**

    ```yaml
    include:
      - docassemble.ALToolbox:intake.yml
    ---
    objects:
      - intake_screener: |
          IntakeQuestionList.using(criteria={"housing": "The applicant needs help with a housing problem."}, problem_type="housing")
    ---
    mandatory: True
    code: |
      intake_screener.gather()
      intake_screener.intake_results
    ```
    """

    def init(self, *pargs, **kwargs):
        super().init(*pargs, **kwargs)
        self.object_type = IntakeQuestion
        self.complete_attribute = "complete"
        self.out_of_questions = False
        self.qualifies = None

        if not hasattr(self, "model"):
            self.model = get_default_model()
            self.max_output_tokens = 4096

        if not hasattr(self, "max_output_tokens"):
            self.max_output_tokens = 4096

        if not hasattr(self, "question_limit"):
            self.question_limit = 10

        if not hasattr(self, "llm_role"):
            self.llm_role = """
            You are an expert intake worker at a law firm. You want to quickly help the client understand if
            the problem they have is one that your firm can help with. You will ask a series of questions to
            determine if the client meets the criteria for your services. You will only ask questions that are
            necessary to determine if the client meets the criteria. If the client does not meet the criteria,
            you will stop asking questions and let them know as soon as possible.
            """
        if not hasattr(self, "problem_type_descriptions"):
            self.problem_type_descriptions = {
                "housing": "problems with housing, such as getting housing or a housing subsidy, eviction or unsafe living conditions",
                "family": "problems with family law, such as divorce, child custody, guardianship, name changes, or domestic violence",
                "employment": "problems with employment law, such as discrimination, wrongful termination, or wage theft",
                "immigration": "problems with immigration, such as getting asylum, temporary protected status, a visa, green card, or citizenship, or avoiding deportation",
                "consumer": "problems with consumer law, such as debt collection, credit reporting, or identity theft",
                "welfare": "problems with public benefits, such as getting food stamps or cash assistance",
                "veterans": "problems with veterans benefits, such as getting disability benefits, appealing a denial, or getting help with housing",
                "health": "problems with health care, such as getting health insurance, Medicaid, or Medicare, or dealing with medical debt",
                "education": "problems with education, such as getting special education services, dealing with school discipline, or getting student loans",
                "criminal": "problems with criminal law, such as getting a public defender, expunging a criminal record, or avoiding deportation",
                "traffic": "problems with driving related rights, such as getting a ticket dismissed, avoiding points on your license, or avoiding a license suspension",
                "torts": "problems with personal injury law, such as getting compensation for an injury, dealing with insurance companies, or suing someone for negligence",
                "disaster": "problems with disaster recovery, such as getting FEMA assistance, dealing with insurance companies, or getting help with rebuilding",
                "elder": "problems with elder law, such as getting help with guardianship, elder abuse, or long-term care",
                "environmental": "problems with environmental law, such as getting help with pollution, land use, or environmental justice",
                "business": "problems with business law, such as forming a business, dealing with contracts, or getting help with a business dispute",
                "tax": "problems with tax law, such as getting help with tax debt, dealing with the IRS, or getting help with tax preparation",
            }

        if not hasattr(self, "reasoning_effort"):
            self.reasoning_effort = "low"

        if not hasattr(self, "skip_moderation"):
            self.skip_moderation = True

    def _classify_problem_type(self):
        """Classifies the problem type based on the user's initial description."""
        return classify_text(
            self.initial_problem_description,
            self.problem_type_descriptions,
            model=self.model,
        )

    def _keep_going(self):
        """Returns True if the user can and needs to answer more questions, False otherwise.

        It respects the limit defined by self.question_limit.

        As a side effect, checks if the user has run out of questions to answer and updates the next question to be asked
        to be a closing message instead of a follow-up.
        """
        self.out_of_questions = len(self.elements) >= self.question_limit
        if self.out_of_questions:
            self.next_question = self._ran_out_of_questions_message()
            return False
        return True

    def need_more_questions(self) -> bool:
        """
        Returns True if the user needs to answer more questions, False otherwise.

        Also has the side effect of checking the user's most recent response to see if it satisfies the criteria
        and updating both the next question to be asked and the current qualification status.

        Returns:
            True if the user needs to answer more questions, False otherwise.

        Example:
        With `intake_screener` configured as an IntakeQuestionList, use in
        the gathering flow. This also updates `qualifies` and `next_question`:

        **Input (interview YAML)**

        ```yaml
        code: |
          intake_screener.there_is_another = intake_screener.need_more_questions()
        ```
        """
        status = self._current_qualification_status()
        self.qualifies = status["qualifies"]
        self.next_question = status["narrative"]
        if not (status["qualifies"] is None):
            return False
        return self._keep_going()

    def _current_qualification_status(self):
        """Returns a dictionary with the user's current qualification status"""
        if not hasattr(self, "problem_type"):
            self.problem_type = self._classify_problem_type()

        criteria = self.criteria.get(self.problem_type, None)
        if not criteria:
            return False

        qualification_prompt = f"""
        Based on the qualification criteria,
        assess whether the user meets at least the *minimum* criteria for the following problem type:
        `{ self.problem_type }`.

        Rely only on the information about in/out criteria that are provided.

        You can have one of 3 possible responses:

        1. The user qualifies (true)
        2. The user does not qualify (false)
        3. You need more information to determine if the user qualifies (null)

        Use direct address. Provide a qualified answer in the narrative, without guaranteeing
        the user will be accepted as a client. All narratives should use plain language at a 6th grade reading level, and
        are written in the active voice.

        Answer in the form of a JSON object like this:

        Example:
        {{"qualifies": null,
        "narrative": "Is your eviction case scheduled for the judge to hear in the next 10 days?"}} # if more information is needed

        Example:
        {{"qualifies": true,
         "narrative": "You probably qualify because you are facing eviction within the next 10 days."}}

        Example:
        {{"qualifies" false,
        "narrative": "You probably do not qualify because your divorce does not involve children and you are not facing domestic violence."}}
        """

        criteria_prompt = f"The only criteria you will rely on in your answer are as follows: \n```{ criteria }\n```"

        results = chat_completion(
            messages=[
                {"role": "system", "content": self.llm_role},
                {"role": "system", "content": qualification_prompt},
                {"role": "system", "content": criteria_prompt},
            ]
            + self._get_thread(),
            model=self.model,
            max_output_tokens=self.max_output_tokens,
            json_mode=True,
            skip_moderation=self.skip_moderation,
            reasoning_effort=self.reasoning_effort,
        )

        if isinstance(results, dict):
            return results

        raise Exception(f"Unexpected response from LLM: { results }")

    def _get_thread(self):
        """Returns a list of messages (with corresponding role) related to the given goal."""
        messages = [
            {"role": "assistant", "content": self.initial_question},
            {"role": "user", "content": self.initial_problem_description},
        ]

        for element in self.elements:
            messages.append({"role": "assistant", "content": element.question})
            messages.append({"role": "user", "content": element.response})

        return messages

    def _ran_out_of_questions_message(self):
        """Returns a message to display when the user has run out of questions to answer."""
        summary_prompt = """
        Explain to the user that you have asked all the questions you need to determine if they qualify for services
        and you still do not have a response. Explain why the answer that they gave was still incomplete.
        """
        return chat_completion(
            messages=[
                {"role": "system", "content": self.llm_role},
            ]
            + self._get_thread()
            + [
                {"role": "system", "content": summary_prompt},
            ],
            model=self.model,
            max_output_tokens=self.max_output_tokens,
            json_mode=False,
        )
