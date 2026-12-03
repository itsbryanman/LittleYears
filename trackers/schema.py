# -*- coding: utf-8 -*-
"""
Custom tracker schemas and value validation.

A schema is a list of field definitions (plain JSON, never code):

    {"key": "minutes", "label": "Minutes outside", "type": "number",
     "unit": "min", "required": true, "min": 0, "max": 600, "chart": true}

Rules that keep history intact:

* a field's ``key`` never changes and is never reused for another type;
  renaming changes only the ``label``;
* removing a field marks it ``retired``; old entries keep their values and
  are still shown with the label from the revision they were recorded with.
"""

import datetime
import decimal
import re

from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime, parse_duration
from django.utils.translation import gettext as _

FIELD_TYPES = {
    "text": "Short text",
    "notes": "Notes",
    "number": "Number",
    "choice": "Choice",
    "multichoice": "Multiple choice",
    "checkbox": "Checkbox",
    "datetime": "Date and time",
    "duration": "Duration",
    "rating": "Rating (1-5)",
}

MAX_FIELDS = 30
MAX_CHOICES = 50
MAX_LABEL = 100
MAX_TEXT = 500
MAX_NOTES = 5000
MAX_PAYLOAD_BYTES = 16 * 1024
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
CHARTABLE = {"number", "duration", "rating", "checkbox"}
ALLOWED_PROPS = {
    "key",
    "label",
    "type",
    "required",
    "unit",
    "choices",
    "min",
    "max",
    "default",
    "chart",
    "retired",
    "help",
}


def slug_key(label):
    key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    if not key or not key[0].isalpha():
        key = "f_" + key
    return key[:40]


def _number(value, name):
    if value is None or value == "":
        return None
    try:
        number = decimal.Decimal(str(value))
    except (decimal.InvalidOperation, ValueError):
        raise ValidationError(_("%(name)s must be a number.") % {"name": name})
    if not number.is_finite():
        raise ValidationError(_("%(name)s must be a number.") % {"name": name})
    return number


def validate_schema(fields, previous_revisions=()):
    """
    Validate and normalise a schema.
    :param previous_revisions: schemas of earlier revisions, used to keep keys
        stable: a key that existed before must keep its type.
    :return: the normalised field list
    :raises ValidationError:
    """
    if not isinstance(fields, list):
        raise ValidationError(_("A tracker schema must be a list of fields."))
    active = [f for f in fields if isinstance(f, dict) and not f.get("retired")]
    if not active:
        raise ValidationError(_("A tracker needs at least one field."))
    if len(fields) > MAX_FIELDS:
        raise ValidationError(
            _("A tracker can have at most %(n)d fields.") % {"n": MAX_FIELDS}
        )
    known_types = {}
    for schema in previous_revisions:
        for field in schema:
            known_types.setdefault(field["key"], field["type"])

    normalised, seen = [], set()
    for index, raw in enumerate(fields):
        if not isinstance(raw, dict):
            raise ValidationError(_("Field %(n)d is not valid.") % {"n": index + 1})
        unknown = set(raw) - ALLOWED_PROPS
        if unknown:
            raise ValidationError(
                _("Unknown field properties: %(p)s") % {"p": ", ".join(sorted(unknown))}
            )
        label = str(raw.get("label") or "").strip()
        if not label or len(label) > MAX_LABEL:
            raise ValidationError(
                _("Field %(n)d needs a label of up to 100 characters.")
                % {"n": index + 1}
            )
        key = raw.get("key") or slug_key(label)
        if not isinstance(key, str) or not KEY_RE.match(key):
            raise ValidationError(
                _("“%(key)s” is not a valid field key.") % {"key": key}
            )
        if key in seen:
            raise ValidationError(
                _("Field key “%(key)s” is used twice.") % {"key": key}
            )
        seen.add(key)
        ftype = raw.get("type")
        if ftype not in FIELD_TYPES:
            raise ValidationError(_("“%(t)s” is not a field type.") % {"t": ftype})
        if key in known_types and known_types[key] != ftype:
            raise ValidationError(
                _(
                    "Field “%(key)s” was a %(old)s field before and cannot become a "
                    "%(new)s field. Add a new field instead."
                )
                % {"key": key, "old": known_types[key], "new": ftype}
            )
        field = {
            "key": key,
            "label": label,
            "type": ftype,
            "required": bool(raw.get("required", False)),
        }
        if raw.get("retired"):
            field["retired"] = True
        if raw.get("help"):
            field["help"] = str(raw["help"])[:200]
        if ftype == "number":
            unit = str(raw.get("unit") or "").strip()
            if len(unit) > 20:
                raise ValidationError(_("Units can be at most 20 characters."))
            field["unit"] = unit
        if ftype in ("number",):
            lo, hi = _number(raw.get("min"), "min"), _number(raw.get("max"), "max")
            if lo is not None and hi is not None and lo > hi:
                raise ValidationError(_("Minimum is larger than maximum."))
            if lo is not None:
                field["min"] = str(lo)
            if hi is not None:
                field["max"] = str(hi)
        if ftype in ("choice", "multichoice"):
            choices = raw.get("choices") or []
            if isinstance(choices, str):
                choices = [c.strip() for c in choices.split(",")]
            choices = [str(c).strip() for c in choices if str(c).strip()]
            if not choices or len(choices) > MAX_CHOICES:
                raise ValidationError(
                    _("Choice field “%(label)s” needs between 1 and 50 options.")
                    % {"label": label}
                )
            if len(set(choices)) != len(choices):
                raise ValidationError(_("Options must be unique."))
            if any(len(c) > MAX_LABEL for c in choices):
                raise ValidationError(_("Options can be at most 100 characters."))
            field["choices"] = choices
        if raw.get("chart") and ftype in CHARTABLE:
            field["chart"] = True
        if raw.get("default") not in (None, "", []):
            field["default"] = clean_value(field, raw["default"])
        normalised.append(field)

    # Keys that existed before but were dropped are kept as retired fields so
    # their values stay labelled in old entries.
    for schema in previous_revisions:
        for old in schema:
            if old["key"] not in seen:
                retired = dict(old, retired=True)
                retired.pop("default", None)
                normalised.append(retired)
                seen.add(old["key"])
    return normalised


def clean_value(field, value):
    """Validate one value against its field and return the stored form."""
    ftype, label = field["type"], field["label"]
    if value in (None, "", []):
        return None
    if ftype == "text":
        value = str(value).strip()
        if len(value) > MAX_TEXT:
            raise ValidationError(_("“%(l)s” is too long.") % {"l": label})
        return value
    if ftype == "notes":
        value = str(value)
        if len(value) > MAX_NOTES:
            raise ValidationError(_("“%(l)s” is too long.") % {"l": label})
        return value
    if ftype == "number":
        number = _number(value, label)
        if "min" in field and number < decimal.Decimal(field["min"]):
            raise ValidationError(
                _("“%(l)s” must be at least %(v)s.") % {"l": label, "v": field["min"]}
            )
        if "max" in field and number > decimal.Decimal(field["max"]):
            raise ValidationError(
                _("“%(l)s” must be at most %(v)s.") % {"l": label, "v": field["max"]}
            )
        exponent = number.as_tuple().exponent
        if exponent < -6 or len(number.as_tuple().digits) > 18 or abs(number) >= 10**12:
            raise ValidationError(_("“%(l)s” has too many digits.") % {"l": label})
        # Stored as a string so the exact decimal survives JSON.
        if number == number.to_integral_value():
            return str(int(number))
        return format(number.normalize(), "f")
    if ftype == "choice":
        if value not in field["choices"]:
            raise ValidationError(_("“%(v)s” is not an option.") % {"v": value})
        return value
    if ftype == "multichoice":
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or any(v not in field["choices"] for v in value):
            raise ValidationError(_("“%(l)s” has an invalid option.") % {"l": label})
        return [c for c in field["choices"] if c in value]
    if ftype == "checkbox":
        if isinstance(value, bool):
            return value
        if str(value).lower() in ("true", "on", "1", "yes"):
            return True
        if str(value).lower() in ("false", "off", "0", "no"):
            return False
        raise ValidationError(_("“%(l)s” must be yes or no.") % {"l": label})
    if ftype == "datetime":
        if isinstance(value, datetime.datetime):
            parsed = value
        else:
            parsed = parse_datetime(str(value))
        if parsed is None:
            raise ValidationError(_("“%(l)s” is not a date and time.") % {"l": label})
        return parsed.isoformat()
    if ftype == "duration":
        if isinstance(value, datetime.timedelta):
            seconds = value.total_seconds()
        elif isinstance(value, (int, float)) or str(value).isdigit():
            seconds = float(value)
        else:
            parsed = parse_duration(str(value))
            if parsed is None:
                raise ValidationError(_("“%(l)s” is not a duration.") % {"l": label})
            seconds = parsed.total_seconds()
        if seconds < 0 or seconds > 7 * 24 * 3600:
            raise ValidationError(_("“%(l)s” is out of range.") % {"l": label})
        return int(seconds)
    if ftype == "rating":
        try:
            rating = int(value)
        except (TypeError, ValueError):
            raise ValidationError(_("“%(l)s” must be 1 to 5.") % {"l": label})
        if not 1 <= rating <= 5:
            raise ValidationError(_("“%(l)s” must be 1 to 5.") % {"l": label})
        return rating
    raise ValidationError(_("Unknown field type."))  # pragma: no cover


def validate_values(schema, values, partial=False):
    """
    Validate a whole entry against its revision's schema.
    Retired fields keep existing values but accept no new ones.
    :return: cleaned values (only non-empty ones are kept)
    """
    import json

    if not isinstance(values, dict):
        raise ValidationError(_("Values must be an object."))
    fields = {f["key"]: f for f in schema}
    unknown = set(values) - set(fields)
    if unknown:
        raise ValidationError(
            _("Unknown fields: %(f)s") % {"f": ", ".join(sorted(unknown))}
        )
    cleaned, errors = {}, {}
    for key, field in fields.items():
        if field.get("retired"):
            if key in values and values[key] not in (None, "", []):
                errors[key] = _("This field is no longer recorded.")
            continue
        try:
            value = clean_value(field, values.get(key))
        except ValidationError as error:
            errors[key] = error.messages[0]
            continue
        if value is None:
            if field.get("required") and not partial:
                errors[key] = _("“%(l)s” is required.") % {"l": field["label"]}
            continue
        cleaned[key] = value
    if errors:
        raise ValidationError(errors)
    if len(json.dumps(cleaned).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValidationError(_("This entry is too large."))
    return cleaned


def display_value(field, value):
    """A value as text for people."""
    if value is None:
        return ""
    ftype = field["type"]
    if ftype == "number" and field.get("unit"):
        return "{} {}".format(value, field["unit"])
    if ftype == "multichoice":
        return ", ".join(value)
    if ftype == "checkbox":
        return _("Yes") if value else _("No")
    if ftype == "duration":
        minutes, seconds = divmod(int(value), 60)
        hours, minutes = divmod(minutes, 60)
        return (
            "{}:{:02d}:{:02d}".format(hours, minutes, seconds)
            if hours
            else "{}:{:02d}".format(minutes, seconds)
        )
    if ftype == "rating":
        return "{}/5".format(value)
    if ftype == "datetime":
        parsed = parse_datetime(value)
        if parsed is not None:
            from django.utils import formats, timezone

            if timezone.is_aware(parsed):
                parsed = timezone.localtime(parsed)
            return formats.date_format(parsed, "SHORT_DATETIME_FORMAT")
    return str(value)
