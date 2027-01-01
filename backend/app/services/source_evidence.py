"""Offline public reference normalization and bounded local product evidence."""

import re
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_SECRET_KEYS = frozenset({"access_token", "auth", "api_key", "apikey", "key", "password", "sig", "signature", "token"})
_TRACKING_KEYS = frozenset({"fbclid", "gclid", "ref", "referrer", "igshid"})
_URL = re.compile(r"https?://[^\s<>\]\[\x00-\x1f]+", re.IGNORECASE)
_PRIVATE_FRAGMENT = re.compile(r"\b[A-Za-z]:[\\/]|[\\/]|@|[?=]|\b(?:token|password|api_key)\s*:", re.IGNORECASE)


def public_reference(url: str):
    from app.services.enrichment import identify

    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None:
        raise ValueError("Use a public page URL without sign-in credentials.")
    try:
        address = ip_address(host)
    except ValueError:
        public = "." in host and not host.endswith((".localhost", ".local", ".internal", ".lan", ".test"))
    else:
        public = address.is_global
    if not public:
        raise ValueError("Use a public website URL.")
    parameters = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=64):
        name = key.casefold()
        if name in _SECRET_KEYS or name.startswith(("x-amz-", "x-goog-")):
            raise ValueError("Remove access tokens and signed parameters from the URL.")
        if not name.startswith("utm_") and name not in _TRACKING_KEYS:
            parameters.append((key, value))
    return identify(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(parameters), "")))


def is_public_reference(url: str) -> bool:
    try:
        public_reference(url)
    except ValueError:
        return False
    return True


def public_title(value: str) -> str:
    """Retain readable local title words while ignoring path and credential fragments."""
    return " ".join(
        part for part in value.split()
        if part.isprintable() and not _PRIVATE_FRAGMENT.search(part) and not part.startswith(".")
    )[:200].strip()


def normalize_reviewed_terms(value: str) -> str:
    if _PRIVATE_FRAGMENT.search(value) or any(not char.isprintable() for char in value):
        raise ValueError("Remove paths, URLs and credentials from the public search terms.")
    result = " ".join(value.split())[:280]
    if not result:
        raise ValueError("Enter public search terms.")
    return result


def manifest_source_fields(data: dict, filename: str) -> list[dict]:
    """Accept the explicit provider identity fields of a structured product manifest."""
    source = data.get("source")
    if filename not in {"product.json", "manifest.json"} or not isinstance(source, dict):
        return []
    fields = {}
    for key, size in (("url", 2048), ("provider", 64), ("product_id", 160), ("application", 64),
                      ("edition", 64), ("title", 160), ("publisher", 160), ("description", 1200)):
        field = source.get(key)
        if isinstance(field, str) and field.strip():
            fields[key] = field.strip()[:size]
    if not all(fields.get(key) for key in ("url", "provider", "product_id", "application", "edition")):
        return []
    try:
        observed = public_reference(fields["url"])
    except ValueError:
        return []
    if not observed.product_id or observed.provider_key != fields["provider"].casefold() or observed.product_id != fields["product_id"]:
        return []
    fields.update(url=observed.canonical_url, provider=observed.provider_key, evidence="structured_manifest")
    return [fields]


def document_references(text: str) -> list[dict]:
    output = {}
    for match in _URL.finditer(text):
        try:
            evidence = public_reference(match[0].rstrip(".,;)'\""))
        except ValueError:
            continue
        if evidence.product_id:
            output[evidence.canonical_url] = {
                "url": evidence.canonical_url, "provider": evidence.provider_key,
                "product_id": evidence.product_id, "evidence": "local_document",
            }
        if len(output) >= 5:
            break
    return list(output.values())
