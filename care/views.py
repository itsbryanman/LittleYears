# -*- coding: utf-8 -*-
import datetime

from django import forms as django_forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _
from django.views import View

from babybuddy.mixins import LoginRequiredMixin, PermissionRequiredMixin
from care import handovers as handover_lib
from care import notify, routines, rules
from care.forms import (
    ActionForm,
    ConditionForm,
    RoutineForm,
    RuleForm,
    TaskForm,
    definition_from_forms,
    initial_from_definition,
    preset_rule,
    PRESETS,
)
from care.models import (
    AutomationRule,
    CareRoutine,
    Handover,
    Notification,
    RoutineRun,
    RoutineStep,
    Task,
)
from events.tracking import emit
from family.scope import can_access_child, child_ids, scope_queryset, visible_children


def visible_tasks(user):
    return scope_queryset(Task.objects.select_related("child", "assignee"), user)


def visible_routines(user):
    return scope_queryset(CareRoutine.objects.select_related("child"), user)


def visible_handovers(user):
    handovers = Handover.objects.prefetch_related("children").select_related(
        "author", "acknowledged_by"
    )
    ids = child_ids(user)
    if ids is not None:
        handovers = handovers.filter(children__in=ids).distinct()
    return handovers


class CareHome(LoginRequiredMixin, View):
    def get(self, request):
        user = request.user
        context = {"presets": PRESETS}
        if user.has_perm("care.view_task"):
            tasks = visible_tasks(user).filter(status=Task.OPEN)
            context["my_tasks"] = tasks.filter(assignee=user)[:10]
            context["tasks"] = tasks.exclude(assignee=user).exclude(
                category="shopping"
            )[:20]
            context["shopping"] = tasks.filter(category="shopping")[:20]
        if user.has_perm("care.view_careroutine"):
            context["routines_today"] = routines.due_today(
                routines=visible_routines(user).filter(active=True)
            )
        if user.has_perm("care.view_handover"):
            context["handovers"] = visible_handovers(user).filter(draft=False)[:5]
            context["drafts"] = visible_handovers(user).filter(draft=True)[:3]
        context["unread"] = notify.unread_count(user)
        return render(request, "care/home.html", context)


# Tasks --------------------------------------------------------------------------


class TaskList(PermissionRequiredMixin, View):
    permission_required = ("care.view_task",)

    def get(self, request):
        status = request.GET.get("status", "open")
        tasks = visible_tasks(request.user)
        if status in (Task.OPEN, Task.DONE, Task.CANCELLED):
            tasks = tasks.filter(status=status)
        page = Paginator(tasks, 50).get_page(request.GET.get("page"))
        return render(
            request,
            "care/task_list.html",
            {
                "page_obj": page,
                "tasks": page.object_list,
                "status": status,
                "is_paginated": page.has_other_pages(),
            },
        )


class TaskEdit(PermissionRequiredMixin, View):
    def get_permission_required(self):
        return ("care.change_task",) if "pk" in self.kwargs else ("care.add_task",)

    def get_task(self):
        if "pk" not in self.kwargs:
            return None
        return get_object_or_404(visible_tasks(self.request.user), pk=self.kwargs["pk"])

    def get(self, request, pk=None):
        task = self.get_task()
        initial = {}
        if task is None and request.GET.get("category") in (
            "shopping",
            "checklist",
            "general",
        ):
            initial["category"] = request.GET["category"]
        form = TaskForm(instance=task, user=request.user, initial=initial)
        return render(request, "care/task_form.html", {"form": form, "task": task})

    def post(self, request, pk=None):
        task = self.get_task()
        form = TaskForm(request.POST, instance=task, user=request.user)
        if form.is_valid():
            saved = form.save(commit=False)
            if task is None:
                saved.created_by = request.user
            saved.save()
            if (
                saved.assignee_id
                and saved.assignee_id != request.user.pk
                and (task is None or task.assignee_id != saved.assignee_id)
            ):
                notify.send(
                    saved.assignee,
                    _("New task for you"),
                    saved.title,
                    link="/care/tasks/",
                    dedupe_key="task-assigned:{}:{}".format(
                        saved.pk, saved.assignee_id
                    ),
                )
            messages.success(request, _("Task saved."))
            return redirect("care:tasks")
        return render(request, "care/task_form.html", {"form": form, "task": task})


class TaskComplete(PermissionRequiredMixin, View):
    permission_required = ("care.change_task",)

    def post(self, request, pk):
        with transaction.atomic():
            task = get_object_or_404(
                visible_tasks(request.user).select_for_update(of=("self",)), pk=pk
            )
            done = request.POST.get("done", "1") == "1"
            if done and task.status != Task.DONE:
                task.status, task.completed_at, task.completed_by = (
                    Task.DONE,
                    timezone.now(),
                    request.user,
                )
                task.save()
                emit(
                    "task.completed",
                    child_id=task.child_id,
                    task=task.pk,
                    actor_id=request.user.pk,
                )
            elif not done and task.status == Task.DONE:
                task.status, task.completed_at, task.completed_by = (
                    Task.OPEN,
                    None,
                    None,
                )
                task.save()
        return redirect(
            request.POST.get("next") if _safe_next(request) else "care:home"
        )


def _safe_next(request):
    from django.utils.http import url_has_allowed_host_and_scheme

    target = request.POST.get("next") or ""
    return bool(target) and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}
    )


# Routines -----------------------------------------------------------------------


class RoutineList(PermissionRequiredMixin, View):
    permission_required = ("care.view_careroutine",)

    def get(self, request):
        return render(
            request,
            "care/routine_list.html",
            {"routines": visible_routines(request.user).prefetch_related("steps")},
        )


class RoutineEdit(PermissionRequiredMixin, View):
    def get_permission_required(self):
        return (
            ("care.change_careroutine",)
            if "pk" in self.kwargs
            else ("care.add_careroutine",)
        )

    def get_routine(self):
        if "pk" not in self.kwargs:
            return None
        return get_object_or_404(
            visible_routines(self.request.user), pk=self.kwargs["pk"]
        )

    def get(self, request, pk=None):
        routine = self.get_routine()
        return render(
            request,
            "care/routine_form.html",
            {
                "form": RoutineForm(instance=routine, user=request.user),
                "routine": routine,
            },
        )

    def post(self, request, pk=None):
        routine = self.get_routine()
        form = RoutineForm(request.POST, instance=routine, user=request.user)
        if form.is_valid():
            with transaction.atomic():
                saved = form.save()
                existing = list(saved.steps.all())
                wanted = form.cleaned_data["steps"]
                # Keep step ids where the text is unchanged so ticks survive edits.
                for index, text in enumerate(wanted):
                    if index < len(existing):
                        step = existing[index]
                        if step.text != text or step.position != index:
                            step.text, step.position = text, index
                            step.save()
                    else:
                        RoutineStep.objects.create(
                            routine=saved, position=index, text=text
                        )
                for step in existing[len(wanted) :]:
                    step.delete()
            messages.success(request, _("Routine saved."))
            return redirect("care:routines")
        return render(
            request, "care/routine_form.html", {"form": form, "routine": routine}
        )


class RoutineRunView(PermissionRequiredMixin, View):
    permission_required = ("care.view_careroutine",)

    def get_run(self, pk, date=None):
        routine = get_object_or_404(visible_routines(self.request.user), pk=pk)
        day = date or timezone.localdate()
        return routine, routines.open_run(routine, day)

    def get(self, request, pk):
        routine, run = self.get_run(pk)
        return render(
            request, "care/routine_run.html", {"routine": routine, "run": run}
        )

    def post(self, request, pk):
        if not request.user.has_perm("care.check_careroutine"):
            raise Http404
        routine, run = self.get_run(pk)
        try:
            step_id = int(request.POST.get("step"))
            routines.check_step(
                run, step_id, request.user, done=request.POST.get("done") == "1"
            )
        except (TypeError, ValueError):
            raise Http404
        return redirect("care:routine-run", pk=routine.pk)


# Automations --------------------------------------------------------------------


def _formsets(data=None, conditions=(), actions=()):
    condition_set = django_forms.formset_factory(
        ConditionForm, extra=max(0, 3 - len(conditions)), max_num=5, absolute_max=5
    )
    action_set = django_forms.formset_factory(
        ActionForm, extra=max(0, 3 - len(actions)), max_num=5, absolute_max=5
    )
    return (
        condition_set(data, prefix="conditions", initial=list(conditions)),
        action_set(data, prefix="actions", initial=list(actions)),
    )


class RuleList(PermissionRequiredMixin, View):
    permission_required = ("care.view_automationrule",)

    def get(self, request):
        rule_list = []
        for rule in AutomationRule.objects.all():
            rule.description = rules.describe(rule.definition)
            rule.last_run = rule.runs.exclude(status="dry_run").first()
            rule_list.append(rule)
        return render(
            request, "care/rule_list.html", {"rules": rule_list, "presets": PRESETS}
        )


class RuleEdit(PermissionRequiredMixin, View):
    def get_permission_required(self):
        return (
            ("care.change_automationrule",)
            if "pk" in self.kwargs
            else ("care.add_automationrule",)
        )

    def get_rule(self):
        if "pk" in self.kwargs:
            return get_object_or_404(AutomationRule, pk=self.kwargs["pk"])
        return None

    def render(self, request, form, conditions, actions, rule):
        return render(
            request,
            "care/rule_form.html",
            {"form": form, "conditions": conditions, "actions": actions, "rule": rule},
        )

    def get(self, request, pk=None):
        rule = self.get_rule()
        source = rule or preset_rule(request.GET.get("preset"))
        if source is not None:
            initial, conditions, actions = initial_from_definition(source)
        else:
            initial, conditions, actions = {"trigger_type": "event"}, [], []
        form = RuleForm(initial=initial, user=request.user)
        condition_set, action_set = _formsets(conditions=conditions, actions=actions)
        return self.render(request, form, condition_set, action_set, rule)

    def post(self, request, pk=None):
        rule = self.get_rule()
        form = RuleForm(request.POST, user=request.user)
        condition_set, action_set = _formsets(request.POST)
        if form.is_valid() and condition_set.is_valid() and action_set.is_valid():
            try:
                definition = definition_from_forms(form, condition_set, action_set)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                if rule is None:
                    rule = AutomationRule(created_by=request.user)
                rule.name = form.cleaned_data["name"]
                rule.definition = definition
                # Schedules restart from now after an edit; nothing fires late.
                rule.schedule_checked_until = None
                rule.save()
                messages.success(request, _("Automation saved."))
                return redirect("care:rule-detail", pk=rule.pk)
        return self.render(request, form, condition_set, action_set, rule)


class RuleDetail(PermissionRequiredMixin, View):
    permission_required = ("care.view_automationrule",)

    def get(self, request, pk):
        rule = get_object_or_404(AutomationRule, pk=pk)
        runs = Paginator(rule.runs.all(), 25).get_page(request.GET.get("page"))
        return render(
            request,
            "care/rule_detail.html",
            {
                "rule": rule,
                "description": rules.describe(rule.definition),
                "page_obj": runs,
                "runs": runs.object_list,
                "is_paginated": runs.has_other_pages(),
                "children": visible_children(request.user),
            },
        )

    def post(self, request, pk):
        rule = get_object_or_404(AutomationRule, pk=pk)
        action = request.POST.get("action")
        if not request.user.has_perm("care.change_automationrule"):
            raise Http404
        child_id = None
        if request.POST.get("child"):
            child = get_object_or_404(
                visible_children(request.user), pk=request.POST["child"]
            )
            child_id = child.pk
        if action == "dry_run":
            run = rules.dry_run(rule, child_id=child_id)
            messages.info(
                request,
                (
                    _("Dry run: the rule would act.")
                    if run.results
                    else _("Dry run: the rule would not act.")
                ),
            )
        elif action == "run":
            rules.run_manually(rule, request.user, child_id=child_id)
            messages.success(request, _("The rule ran."))
        elif action == "pause":
            rule.paused_until = timezone.now() + datetime.timedelta(
                hours=int(request.POST.get("hours", 24))
            )
            rule.save(update_fields=["paused_until"])
            messages.info(request, _("Paused."))
        elif action == "resume":
            rule.paused_until = None
            rule.enabled = True
            rule.schedule_checked_until = None
            rule.save(
                update_fields=["paused_until", "enabled", "schedule_checked_until"]
            )
            messages.info(request, _("Resumed."))
        elif action == "disable":
            rule.enabled = False
            rule.save(update_fields=["enabled"])
            messages.info(request, _("Disabled."))
        elif action == "delete" and request.user.has_perm("care.delete_automationrule"):
            rule.delete()
            messages.info(request, _("Deleted."))
            return redirect("care:rules")
        return redirect("care:rule-detail", pk=rule.pk)


# Handovers ----------------------------------------------------------------------


class HandoverList(PermissionRequiredMixin, View):
    permission_required = ("care.view_handover",)

    def get(self, request):
        page = Paginator(visible_handovers(request.user), 20).get_page(
            request.GET.get("page")
        )
        return render(
            request,
            "care/handover_list.html",
            {
                "page_obj": page,
                "handovers": page.object_list,
                "is_paginated": page.has_other_pages(),
            },
        )


class HandoverCreate(PermissionRequiredMixin, View):
    permission_required = ("care.add_handover",)

    def period(self, request):
        start, end = handover_lib.default_period(request.user)
        custom = parse_datetime(
            request.GET.get("start") or request.POST.get("start") or ""
        )
        if custom is not None:
            if timezone.is_naive(custom):
                custom = timezone.make_aware(custom)
            start = max(custom, end - datetime.timedelta(hours=48))
        return start, end

    def get(self, request):
        start, end = self.period(request)
        children = list(visible_children(request.user))
        health = request.user.has_perm("core.view_medication")
        summary = handover_lib.build_summary(
            children, start, end, include_health=health
        )
        return render(
            request,
            "care/handover_form.html",
            {"summary": summary, "start": start, "end": end, "health": health},
        )

    def post(self, request):
        start, end = self.period(request)
        children = list(visible_children(request.user))
        health = (
            request.user.has_perm("core.view_medication")
            and request.POST.get("include_health") == "1"
        )
        notes = (request.POST.get("notes") or "")[:4000]
        with transaction.atomic():
            handover = Handover.objects.create(
                author=request.user,
                period_start=start,
                period_end=end,
                summary=handover_lib.build_summary(
                    children, start, end, include_health=health
                ),
                notes=notes,
            )
            handover.children.set(children)
            emit("handover.created", handover=handover.pk, actor_id=request.user.pk)
        messages.success(request, _("Handover shared."))
        return redirect("care:handover-detail", pk=handover.pk)


class HandoverDetail(PermissionRequiredMixin, View):
    permission_required = ("care.view_handover",)

    def get(self, request, pk):
        handover = get_object_or_404(visible_handovers(request.user), pk=pk)
        summary = handover_lib.for_viewer(handover.summary, request.user)
        return render(
            request,
            "care/handover_detail.html",
            {"handover": handover, "summary": summary},
        )

    def post(self, request, pk):
        handover = get_object_or_404(visible_handovers(request.user), pk=pk)
        action = request.POST.get("action", "acknowledge")
        if (
            action == "acknowledge"
            and handover.author_id != request.user.pk
            and not handover.draft
        ):
            if handover.acknowledged_at is None:
                handover.acknowledged_by, handover.acknowledged_at = (
                    request.user,
                    timezone.now(),
                )
                handover.save(update_fields=["acknowledged_by", "acknowledged_at"])
                messages.success(request, _("Handover acknowledged."))
        elif (
            action == "share"
            and handover.draft
            and request.user.has_perm("care.change_handover")
        ):
            handover.draft = False
            handover.author = request.user
            handover.notes = (request.POST.get("notes") or handover.notes)[:4000]
            handover.save(update_fields=["draft", "author", "notes"])
            emit("handover.created", handover=handover.pk, actor_id=request.user.pk)
            messages.success(request, _("Handover shared."))
        return redirect("care:handover-detail", pk=handover.pk)


# Notifications ------------------------------------------------------------------


class Inbox(LoginRequiredMixin, View):
    def get(self, request):
        page = Paginator(Notification.objects.filter(user=request.user), 30).get_page(
            request.GET.get("page")
        )
        return render(
            request,
            "care/inbox.html",
            {
                "page_obj": page,
                "notifications": page.object_list,
                "is_paginated": page.has_other_pages(),
            },
        )

    def post(self, request):
        Notification.objects.filter(user=request.user, read_at__isnull=True).update(
            read_at=timezone.now()
        )
        return redirect("care:inbox")
