"""Reads an account's profile details from the records and settings files."""

from typing import Any

from teamsleuth.aliases import Row
from teamsleuth.util import clean_name

APP_SETTINGS = "app_settings.json"
ECS_FILE = "ecs_request_param.json"
FOUND_DATABASES = "names of its databases"
FOUND_PROFILE = "a profile record"
FOUND_SIGN_IN = "names of sign-in entries in Local Storage"
FOUND_ACTIVE = f"active_users in {APP_SETTINGS}"
FOUND_ECS = ECS_FILE
FOUND_ME = "the account the conversations are shown from"
NO_PROFILE = "No profile record for this account was found"
NO_SETTINGS = "Built when a case saved by an earlier version was opened: the app’s settings files are not in the case, so anything only they hold is missing"
ORG_PREFIX = "8:orgid:"
LABELLED = (
    ("Given name", "givenName"),
    ("Surname", "surname"),
    ("Alias", "alias"),
    ("Preferred language", "preferredLanguage"),
    ("Office", "physicalDeliveryOfficeName"),
    ("Account enabled (as stored)", "accountEnabled"),
    ("SIP address", "sipProxyAddress"),
)
ECS_LABELS = (("Region", "region"), ("Country", "countryCode"), ("Locale", "locale"), ("Cloud (as stored)", "cloud"), ("Licence categories", "teamsLicenseCategory"))
ACTIVE_LABELS = (("active_users state (as stored)", "state"), ("active_users cloudType (as stored)", "cloudType"))


def user_key(ident: Any) -> str:
    """Give an account ID in lower case without the organisation prefix."""
    return str(ident or "").strip().lower().removeprefix(ORG_PREFIX)


def _text(value: Any) -> str:
    """Show a stored value as text; lists are joined and empty values give nothing."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(filter(None, (_text(item) for item in value)))
    return "" if value is None or isinstance(value, dict) else str(value).strip()


def _joined(*values: Any) -> str:
    """Join the different non-empty values with commas."""
    return ", ".join(dict.fromkeys(filter(None, map(_text, values))))


def _labelled(pairs: tuple[tuple[str, str], ...], value: Row) -> list[str]:
    """Write the fields that have a value as label: value."""
    return [f"{label}: {found}" for label, key in pairs if (found := _text(value.get(key)))]


def profile_fields(value: Row) -> dict[str, str]:
    """Pick the main details out of a stored profile."""
    phones = [item.get("number") for item in value.get("phones") or [] if isinstance(item, dict)]
    return {
        "name": clean_name(value.get("displayName")),
        "email": _text(value.get("email") or value.get("mail") or value.get("$$email")),
        "upn": _text(value.get("userPrincipalName")),
        "organization": _text(value.get("tenantName")),
        "job_title": _text(value.get("jobTitle")),
        "department": _text(value.get("department")),
        "company": _text(value.get("companyName")),
        "phone": _joined(value.get("telephoneNumber"), value.get("mobile"), *phones),
        "account_type": _joined(value.get("userType"), value.get("type")),
        "mri": _text(value.get("mri")),
    }


def other_details(profile: Row, ecs: Row, active: Row) -> str:
    """List the remaining profile, region and sign-in details as one text."""
    addresses = _text(profile.get("smtpAddresses"))
    return "; ".join([*_labelled(LABELLED, profile), *([f"E-mail addresses: {addresses}"] if addresses else []), *_labelled(ECS_LABELS, ecs), *_labelled(ACTIVE_LABELS, active)])
