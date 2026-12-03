# -*- coding: utf-8 -*-
import datetime
import decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import Child
from family.scope import visible_children
from trackers import schema as tracker_schema
from trackers.models import TrackerDefinition


class DefinitionForm(forms.ModelForm):
    class Meta:
        model = TrackerDefinition
        fields = [
            "name",
            "description",
            "category",
            "icon",
            "quick_log",
            "children",
            "archived",
        ]
        widgets = {"children": forms.CheckboxSelectMultiple}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["children"].queryset = visible_children(user)
        self.fields["children"].label_from_instance = lambda c: c.name()


class FieldForm(forms.Form):
    key = forms.CharField(required=False, widget=forms.HiddenInput)
    label = forms.CharField(max_length=100, required=False, label=_("Label"))
    type = forms.ChoiceField(
        choices=[("", "—")] + list(tracker_schema.FIELD_TYPES.items()),
        required=False,
        label=_("Type"),
    )
    required = forms.BooleanField(required=False, label=_("Required"))
    unit = forms.CharField(max_length=20, required=False, label=_("Unit"))
    choices = forms.CharField(
        max_length=2000,
        required=False,
        label=_("Options"),
        help_text=_("For choice fields, separated by commas."),
    )
    min = forms.DecimalField(required=False, label=_("Minimum"))
    max = forms.DecimalField(required=False, label=_("Maximum"))
    chart = forms.BooleanField(required=False, label=_("Chart"))
    remove = forms.BooleanField(
        required=False,
        label=_("Stop recording"),
        help_text=_("Existing values are kept."),
    )

    def __init__(self, *args, locked_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.locked_type = locked_type
        if locked_type:
            self.fields["type"].disabled = True
            self.fields["type"].initial = locked_type

    def to_field(self):
        data = self.cleaned_data
        if not data.get("label") or not (data.get("type") or self.locked_type):
            return None
        field = {
            "label": data["label"],
            "type": self.locked_type or data["type"],
            "required": data.get("required", False),
        }
        if data.get("key"):
            field["key"] = data["key"]
        for name in ("unit", "choices"):
            if data.get(name):
                field[name] = data[name]
        for name in ("min", "max"):
            if data.get(name) is not None:
                field[name] = str(data[name])
        if data.get("chart"):
            field["chart"] = True
        if data.get("remove"):
            field["retired"] = True
        return field


BaseFieldFormSet = forms.formset_factory(FieldForm, extra=3, max_num=30)


class FieldFormSet(BaseFieldFormSet):
    def __init__(self, *args, known_types=None, **kwargs):
        self.known_types = known_types or {}
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        key = None
        if self.is_bound:
            key = self.data.get("{}-{}-key".format(self.prefix, index))
        elif index < len(self.initial or []):
            key = self.initial[index].get("key")
        kwargs["locked_type"] = self.known_types.get(key)
        return kwargs

    def schema(self):
        return [f for f in (form.to_field() for form in self.forms) if f]


def initial_fields(revision):
    initial = []
    for field in revision.fields if revision else []:
        if field.get("retired"):
            continue
        initial.append(
            {
                "key": field["key"],
                "label": field["label"],
                "type": field["type"],
                "required": field.get("required", False),
                "unit": field.get("unit", ""),
                "choices": ", ".join(field.get("choices", [])),
                "min": field.get("min"),
                "max": field.get("max"),
                "chart": field.get("chart", False),
            }
        )
    return initial


def _form_field(field):
    label = field["label"]
    required = field.get("required", False)
    ftype = field["type"]
    kwargs = {"label": label, "required": required, "help_text": field.get("help", "")}
    if ftype == "text":
        return forms.CharField(max_length=tracker_schema.MAX_TEXT, **kwargs)
    if ftype == "notes":
        return forms.CharField(
            max_length=tracker_schema.MAX_NOTES,
            widget=forms.Textarea(attrs={"rows": 3}),
            **kwargs,
        )
    if ftype == "number":
        if field.get("unit"):
            kwargs["label"] = "{} ({})".format(label, field["unit"])
        return forms.DecimalField(
            min_value=decimal.Decimal(field["min"]) if "min" in field else None,
            max_value=decimal.Decimal(field["max"]) if "max" in field else None,
            widget=forms.NumberInput(attrs={"step": "any", "inputmode": "decimal"}),
            **kwargs,
        )
    if ftype == "choice":
        return forms.ChoiceField(
            choices=[("", "—")] + [(c, c) for c in field["choices"]],
            widget=forms.RadioSelect if len(field["choices"]) <= 6 else forms.Select,
            **kwargs,
        )
    if ftype == "multichoice":
        return forms.MultipleChoiceField(
            choices=[(c, c) for c in field["choices"]],
            widget=forms.CheckboxSelectMultiple,
            **kwargs,
        )
    if ftype == "checkbox":
        # Unticked is a recorded "no", not a missing value.
        kwargs["required"] = False
        return forms.BooleanField(**kwargs)
    if ftype == "datetime":
        return forms.DateTimeField(
            widget=forms.DateTimeInput(attrs={"type": "datetime-local"}), **kwargs
        )
    if ftype == "duration":
        kwargs["help_text"] = kwargs["help_text"] or _("Minutes")
        return forms.DecimalField(
            min_value=0,
            max_value=7 * 24 * 60,
            widget=forms.NumberInput(attrs={"step": "any", "inputmode": "decimal"}),
            **kwargs,
        )
    if ftype == "rating":
        return forms.TypedChoiceField(
            choices=[("", "—")] + [(str(i), str(i)) for i in range(1, 6)],
            coerce=int,
            widget=forms.RadioSelect,
            **kwargs,
        )
    raise ValueError(ftype)  # pragma: no cover


class EntryForm(forms.Form):
    """An entry form generated from a tracker revision."""

    child = forms.ModelChoiceField(queryset=Child.objects.none(), label=_("Child"))
    time = forms.DateTimeField(
        label=_("Time"),
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )
    attachment = forms.FileField(
        required=False,
        label=_("Photo or document"),
        help_text=_("Optional. Images or PDF, up to 15 MB. Stored privately."),
    )

    def __init__(self, *args, definition, revision, user, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.definition, self.revision, self.instance = definition, revision, instance
        children = visible_children(user)
        limited = list(definition.children.values_list("pk", flat=True))
        if limited:
            children = children.filter(pk__in=limited)
        self.fields["child"].queryset = children
        self.fields["child"].label_from_instance = lambda c: c.name()
        if children.count() == 1 and not self.is_bound:
            self.initial.setdefault("child", children.first())
        if not self.is_bound and not instance:
            self.initial["time"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        self.value_keys = []
        for field in revision.fields:
            if field.get("retired"):
                continue
            name = "v_" + field["key"]
            self.fields[name] = _form_field(field)
            self.value_keys.append((name, field))
            if instance is not None and field["key"] in instance.values:
                value = instance.values[field["key"]]
                if field["type"] == "duration":
                    value = round(value / 60, 2)
                elif field["type"] == "datetime":
                    value = value[:16]
                self.initial[name] = value
            elif "default" in field and not self.is_bound:
                self.initial[name] = field["default"]
        if instance is not None:
            self.initial["child"] = instance.child
            self.initial["time"] = timezone.localtime(instance.time).strftime(
                "%Y-%m-%dT%H:%M"
            )
        from family.scope import can_view_media

        if not can_view_media(user):
            self.fields.pop("attachment")

    def clean_time(self):
        value = self.cleaned_data["time"]
        if value > timezone.now() + datetime.timedelta(minutes=1):
            raise ValidationError(_("Date/time can not be in the future."))
        return value

    def clean(self):
        cleaned = super().clean()
        raw = {}
        for name, field in self.value_keys:
            value = cleaned.get(name)
            if field["type"] == "duration" and value is not None:
                value = int(value * 60)
            elif field["type"] == "number" and value is not None:
                value = str(value)
            elif field["type"] == "checkbox":
                value = bool(value)
            raw[field["key"]] = value
        try:
            cleaned["values"] = tracker_schema.validate_values(
                self.revision.fields, raw
            )
        except ValidationError as error:
            if hasattr(error, "error_dict"):
                for key, errors in error.error_dict.items():
                    target = "v_" + key
                    self.add_error(target if target in self.fields else None, errors)
            else:
                self.add_error(None, error)
        return cleaned
