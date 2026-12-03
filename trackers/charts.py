# -*- coding: utf-8 -*-
"""Charts for tracker fields marked ``chart``."""

import decimal

import plotly.graph_objs as go
import plotly.offline as plotly
from django.utils import timezone

from reports import utils

MAX_POINTS = 2000


def series(definition, entries, field_key):
    """{child name: ([times], [values])} for one field, oldest first."""
    data = {}
    for entry in entries.order_by("time")[:MAX_POINTS]:
        if field_key not in entry.values:
            continue
        value = entry.values[field_key]
        if isinstance(value, bool):
            value = 1 if value else 0
        elif isinstance(value, str):
            try:
                value = float(decimal.Decimal(value))
            except (decimal.InvalidOperation, ValueError):
                continue
        times, values = data.setdefault(entry.child.first_name, ([], []))
        times.append(timezone.localtime(entry.time))
        values.append(value)
    return data


def chart_fields(definition):
    fields = {}
    for revision in definition.revisions.all():
        for field in revision.fields:
            if field.get("chart"):
                fields[field["key"]] = field
    return list(fields.values())


def render(definition, entries):
    """HTML for each charted field, or [] when there is nothing to plot."""
    out = []
    for field in chart_fields(definition):
        data = series(definition, entries, field["key"])
        if not data:
            continue
        traces = []
        for name, (times, values) in data.items():
            if field["type"] == "duration":
                values = [v / 60 for v in values]
            traces.append(
                go.Scatter(name=name, x=times, y=values, mode="lines+markers")
            )
        layout = utils.default_graph_layout_options()
        layout["title"] = "<b>{}</b>".format(field["label"])
        unit = field.get("unit") or ("min" if field["type"] == "duration" else "")
        layout["yaxis"]["title"] = unit
        layout["showlegend"] = len(traces) > 1
        layout["height"] = 320
        layout["margin"] = {"b": 40, "t": 60, "l": 50, "r": 20}
        figure = go.Figure({"data": traces, "layout": go.Layout(**layout)})
        html, js = utils.split_graph_output(
            plotly.plot(figure, output_type="div", include_plotlyjs=False)
        )
        count = sum(len(v[1]) for v in data.values())
        out.append({"label": field["label"], "html": html, "js": js, "count": count})
    return out
